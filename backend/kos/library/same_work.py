"""Two sources that are the same work: you uploaded the PDF and later it arrived again
from Zotero (or as the open-access copy), with a slightly different file. The same
file is detected by its content; a different file of the same article is found here:

* both are linked to the same study in Estudios, or
* both show the same DOI on their first pages (an article prints its own DOI there),
  or one shows the DOI of the study the other is linked to.

«Unir» keeps one and archives the other, moving to the one kept what you made on the
archived one: highlights, place in courses, sections, branches, authors, links and the
study. Claims that cite the archived one keep citing it: its text is still there (an
archived source is only hidden), so no citation breaks. It is recorded in the audit
log and the archived source says which one it was joined to.
"""

import uuid
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from kos.models import (
    AuditLog,
    CourseMaterial,
    PdfAnnotation,
    Publication,
    Reference,
    ReferenceMention,
    Source,
    SourceAuthor,
    SourceDiscipline,
    SourceLink,
    SourceSection,
    SourceSegment,
    SourceStatus,
)

FIRST_PAGES = 2


class SameWorkError(Exception):
    pass


async def _first_page_dois(db: AsyncSession) -> dict[uuid.UUID, set[str]]:
    rows = (
        await db.execute(
            select(ReferenceMention.source_id, Reference.doi)
            .join(Reference, Reference.id == ReferenceMention.reference_id)
            .join(SourceSegment, SourceSegment.id == ReferenceMention.segment_id)
            .where(
                ReferenceMention.kind == "doi",
                Reference.doi.is_not(None),
                or_(
                    SourceSegment.loc_page_start.is_(None),
                    SourceSegment.loc_page_start <= FIRST_PAGES,
                ),
            )
        )
    ).all()
    out: dict[uuid.UUID, set[str]] = defaultdict(set)
    for sid, doi in rows:
        out[sid].add(doi)
    return out


async def groups(db: AsyncSession, source_id: uuid.UUID | None = None) -> list[dict[str, Any]]:
    """Groups of live sources that look like the same work, with the reason."""
    live = {
        s.id: s
        for s in (
            await db.scalars(
                select(Source)
                .where(Source.status != SourceStatus.archived)
                .options(selectinload(Source.versions))
            )
        ).all()
    }
    pubs = {
        p.id: p
        for p in (
            await db.scalars(
                select(Publication).where(
                    Publication.id.in_(
                        {s.publication_id for s in live.values() if s.publication_id}
                    )
                )
            )
        ).all()
    }
    keys: dict[str, set[uuid.UUID]] = defaultdict(set)
    why: dict[str, str] = {}
    for s in live.values():
        if s.publication_id:
            keys[f"pub:{s.publication_id}"].add(s.id)
            why[f"pub:{s.publication_id}"] = "vinculadas al mismo estudio"
            pub = pubs.get(s.publication_id)
            if pub is not None and pub.doi:
                keys[f"doi:{pub.doi}"].add(s.id)
                why.setdefault(f"doi:{pub.doi}", f"mismo DOI ({pub.doi})")
    for sid, dois in (await _first_page_dois(db)).items():
        if sid not in live:
            continue
        for doi in dois:
            keys[f"doi:{doi}"].add(sid)
            why.setdefault(f"doi:{doi}", f"mismo DOI ({doi})")
    # join overlapping groups (a pair found both ways is one group)
    found: list[tuple[set[uuid.UUID], list[str]]] = []
    for key, ids in keys.items():
        if len(ids) < 2:
            continue
        for members, reasons in found:
            if members & ids:
                members |= ids
                if why[key] not in reasons:
                    reasons.append(why[key])
                break
        else:
            found.append((set(ids), [why[key]]))
    out = []
    for members, reasons in found:
        if source_id is not None and source_id not in members:
            continue
        ordered = sorted((live[i] for i in members), key=lambda s: s.created_at)
        out.append(
            {
                "reasons": reasons,
                "sources": [
                    {
                        "id": str(s.id),
                        "title": s.title,
                        "created_at": s.created_at,
                        "files": len(s.versions),
                        "publication_id": str(s.publication_id) if s.publication_id else None,
                    }
                    for s in ordered
                ],
            }
        )
    return out


async def join(db: AsyncSession, keep: Source, other: Source) -> dict[str, int]:
    """Keep ``keep``; archive ``other`` after moving to ``keep`` what the user made on
    it. Citations of ``other`` keep pointing at its (archived, still stored) text."""
    if keep.id == other.id:
        raise SameWorkError("es la misma fuente")
    if keep.status == SourceStatus.archived:
        raise SameWorkError("la fuente que quieres conservar está archivada: restáurala antes")
    moved: dict[str, int] = {}
    moved["highlights"] = (
        await db.execute(
            update(PdfAnnotation)
            .where(PdfAnnotation.source_id == other.id, PdfAnnotation.external_key.is_(None))
            .values(source_id=keep.id)
        )
    ).rowcount
    # imported highlights move unless the kept source already has the same one
    kept_keys = set(
        (
            await db.scalars(
                select(PdfAnnotation.external_key).where(
                    PdfAnnotation.source_id == keep.id, PdfAnnotation.external_key.is_not(None)
                )
            )
        ).all()
    )
    for a in (
        await db.scalars(
            select(PdfAnnotation).where(
                PdfAnnotation.source_id == other.id, PdfAnnotation.external_key.is_not(None)
            )
        )
    ).all():
        if a.external_key not in kept_keys:
            a.source_id = keep.id
            moved["highlights"] += 1
    n = 0
    have = {
        (m.course_id, m.lesson_id)
        for m in (
            await db.scalars(select(CourseMaterial).where(CourseMaterial.source_id == keep.id))
        ).all()
    }
    for m in (
        await db.scalars(select(CourseMaterial).where(CourseMaterial.source_id == other.id))
    ).all():
        if (m.course_id, m.lesson_id) in have:
            await db.delete(m)
        else:
            m.source_id = keep.id
            n += 1
    moved["course_materials"] = n
    for model, col in (
        (SourceSection, SourceSection.section_key),
        (SourceDiscipline, SourceDiscipline.discipline_id),
    ):
        mine = set((await db.scalars(select(col).where(model.source_id == keep.id))).all())
        for row in (await db.scalars(select(model).where(model.source_id == other.id))).all():
            value = getattr(row, col.key)
            if value not in mine:
                db.add(model(source_id=keep.id, **{col.key: value}))
                mine.add(value)
    if not keep.author_rows and other.author_rows:
        for r in other.author_rows:
            db.add(SourceAuthor(source_id=keep.id, person_id=r.person_id, position=r.position))
        keep.authors_text = keep.authors_text or other.authors_text
    links = 0
    for link in (
        await db.scalars(
            select(SourceLink).where(or_(SourceLink.a_id == other.id, SourceLink.b_id == other.id))
        )
    ).all():
        peer = link.b_id if link.a_id == other.id else link.a_id
        if peer == keep.id:
            await db.delete(link)
            continue
        a, b = sorted([keep.id, peer], key=str)
        dup = await db.scalar(
            select(SourceLink.id).where(SourceLink.a_id == a, SourceLink.b_id == b)
        )
        if dup:
            await db.delete(link)
        else:
            link.a_id, link.b_id = a, b
            links += 1
    moved["links"] = links
    if keep.publication_id is None and other.publication_id is not None:
        from kos.evidence import service as ev

        await ev.link_source(db, keep, other.publication_id)
    other.status_before_archive = other.status.value
    other.status = SourceStatus.archived
    other.notes = ((other.notes or "") + f"\nUnida a «{keep.title}» ({keep.id}).").strip()
    other.updated_at = datetime.now(UTC)
    db.add(
        AuditLog(
            actor="user",
            action="source.joined",
            subject_table="sources",
            subject_id=str(keep.id),
            after={"joined": str(other.id), "title": other.title, **moved},
        )
    )
    await db.commit()
    return moved
