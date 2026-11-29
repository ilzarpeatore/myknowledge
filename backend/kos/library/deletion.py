"""Delete a source for good: the «papelera» is archiving, and only an archived source
can be deleted. Before deleting, ``impact`` says what will be lost.

What goes: the stored files, everything derived from them (pages, fragments, search
vectors, transcript sections, reference mentions), its place in sections, branches,
courses and links, the evidence that quotes it, the claims left with no evidence at
all (with their cards, checks and contradictions), and the cards made from it.
What stays: concepts the user accepted (even if left without claims), claims that
still have evidence
from other sources, studies (publications), the audit log (title and file hashes) and
any backup made before. A claim that is evidence of a relationship loses that role.

Concepts the AI **proposed** from this source and that are left with nothing (no
claim, no card, no relationship, no accepted definition) are archived, not deleted:
otherwise the next extraction would find them by name and reuse them (it happened
with concepts in the wrong language). They can be restored from Conceptos.
"""

import asyncio
import uuid
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kos.library.blobstore import LocalBlobStore
from kos.models import (
    AuditLog,
    Claim,
    ClaimEntity,
    Entity,
    EntityAlias,
    EntityDefinition,
    Evidence,
    Flashcard,
    ReferenceMention,
    Relationship,
    RelationshipEvidence,
    Source,
    SourceSegment,
    SourceStatus,
    SourceVersion,
)


class DeletionError(Exception):
    pass


def _segments(source_id: uuid.UUID):
    return (
        select(SourceSegment.id)
        .join(SourceVersion, SourceVersion.id == SourceSegment.source_version_id)
        .where(SourceVersion.source_id == source_id)
    )


def _orphan_claims(source_id: uuid.UUID):
    """Claims whose every piece of evidence quotes this source."""
    segs = _segments(source_id)
    quoting = select(Evidence.claim_id).where(Evidence.segment_id.in_(segs))
    elsewhere = select(Evidence.claim_id).where(Evidence.segment_id.not_in(segs))
    return select(Claim.id).where(Claim.id.in_(quoting), Claim.id.not_in(elsewhere))


def _left_empty(candidates: list[uuid.UUID], ignoring: list[uuid.UUID] | None = None):
    """Of these concepts, the AI proposals with nothing left to hold them (``ignoring``
    claims that are about to be deleted)."""
    claims = select(ClaimEntity.entity_id)
    if ignoring:
        claims = claims.where(ClaimEntity.claim_id.not_in(ignoring))
    return select(Entity.id).where(
        Entity.id.in_(candidates),
        Entity.status == "proposed",
        Entity.origin == "ai",
        Entity.id.not_in(claims),
        Entity.id.not_in(select(Flashcard.entity_id)),
        Entity.id.not_in(select(Relationship.source_entity_id)),
        Entity.id.not_in(select(Relationship.target_entity_id)),
        Entity.id.not_in(
            select(EntityDefinition.entity_id).where(EntityDefinition.status == "current")
        ),
        Entity.id.not_in(select(Entity.parent_id).where(Entity.parent_id.is_not(None))),
    )


async def _concepts_of(db: AsyncSession, claim_ids: list[uuid.UUID]) -> list[uuid.UUID]:
    if not claim_ids:
        return []
    return list(
        (
            await db.scalars(
                select(ClaimEntity.entity_id).where(ClaimEntity.claim_id.in_(claim_ids)).distinct()
            )
        ).all()
    )


async def impact(db: AsyncSession, source: Source) -> dict[str, Any]:
    segs = _segments(source.id)
    count = lambda stmt: db.scalar(select(func.count()).select_from(stmt.subquery()))  # noqa: E731
    orphans = _orphan_claims(source.id)
    orphan_ids = list((await db.scalars(orphans)).all())
    touched = await _concepts_of(db, orphan_ids)
    archived = len((await db.scalars(_left_empty(touched, orphan_ids))).all()) if touched else 0
    return {
        "concepts_archived": archived,
        "title": source.title,
        "archived": source.status == SourceStatus.archived,
        "files": len(source.versions),
        "bytes": sum(v.size_bytes for v in source.versions),
        "fragments": await count(segs),
        "claims_deleted": await count(orphans),
        "claims_losing_a_quote": await count(
            select(Evidence.claim_id)
            .where(Evidence.segment_id.in_(segs), Evidence.claim_id.not_in(orphans))
            .distinct()
        ),
        "cards_deleted": await count(
            select(Flashcard.id).where(
                (Flashcard.segment_id.in_(segs)) | (Flashcard.claim_id.in_(orphans))
            )
        ),
        "references_mentions": await count(
            select(ReferenceMention.id).where(ReferenceMention.source_id == source.id)
        ),
    }


async def delete_source(db: AsyncSession, store: LocalBlobStore, source: Source) -> dict:
    if source.status != SourceStatus.archived:
        raise DeletionError("archívala primero: solo se elimina lo que está en archivados")
    summary = await impact(db, source)
    segs = _segments(source.id)
    orphans = list((await db.scalars(_orphan_claims(source.id))).all())
    keys = [(v.storage_key, v.sha256) for v in source.versions]

    # knowledge that only this source backed
    await db.execute(
        delete(Flashcard).where(
            (Flashcard.segment_id.in_(segs)) | (Flashcard.claim_id.in_(orphans))
        )
    )
    await db.execute(
        delete(RelationshipEvidence).where(
            (RelationshipEvidence.segment_id.in_(segs))
            | (RelationshipEvidence.claim_id.in_(orphans))
        )
    )
    await db.execute(delete(Evidence).where(Evidence.segment_id.in_(segs)))
    touched = await _concepts_of(db, orphans)
    if orphans:
        await db.execute(delete(Claim).where(Claim.id.in_(orphans)))
    archived_concepts: list[uuid.UUID] = []
    if touched:
        archived_concepts = list((await db.scalars(_left_empty(touched))).all())
        if archived_concepts:
            await db.execute(
                update(Entity).where(Entity.id.in_(archived_concepts)).values(status="archived")
            )
    summary["concepts_archived"] = len(archived_concepts)
    await db.execute(
        update(EntityAlias)
        .where(EntityAlias.source_segment_id.in_(segs))
        .values(source_segment_id=None)
    )
    # the source and everything derived from it (cascades: pages, fragments, vectors,
    # transcript sections, extractions, mentions, sections, branches, links, courses)
    await db.execute(delete(SourceVersion).where(SourceVersion.source_id == source.id))
    db.add(
        AuditLog(
            actor="user",
            action="source.deleted",
            subject_table="sources",
            subject_id=str(source.id),
            before={
                "title": source.title,
                "url": source.url,
                "file_sha256": [sha for _, sha in keys],
                **{k: v for k, v in summary.items() if k not in ("title", "archived")},
            },
        )
    )
    sid = source.id
    db.expunge(source)
    await db.execute(delete(Source).where(Source.id == sid))
    await db.commit()

    # files last: if the database step failed, nothing is lost
    for key, _ in keys:
        try:
            path = store.path_for(key)
            await asyncio.to_thread(path.unlink, True)
        except (OSError, ValueError):
            pass  # a missing file is not an error here
    return summary
