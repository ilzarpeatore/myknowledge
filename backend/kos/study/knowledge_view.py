"""The knowledge of a lesson, a module or a whole course, derived from evidence.

Nothing here extracts anything. Knowledge is extracted **once per source**, which is
where a citation can be anchored: ``Evidence`` points at one segment of one source
version, and the quote is verified against that segment. A lesson, a module and a
course are three ways of *grouping* the same claims:

    Claim -> Evidence -> SourceSegment -> SourceVersion -> Source
          -> CourseMaterial(lesson_id) -> Lesson -> CourseModule -> Course

So "the knowledge of a module" is a query, not a second extraction. Extracting at
module level would pay the model twice for the same text, leave claims with no exact
segment to cite, and invalidate the module every time one more video finishes
transcribing. A lesson already groups several sources (slides + video + notes): the
union is the same operation at every level.
"""

import uuid
from typing import Any

from sqlalchemy import distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kos.knowledge import extraction as kx
from kos.models import (
    ClaimEntity,
    CourseMaterial,
    Entity,
    Evidence,
    KnowledgeExtraction,
    Lesson,
    Source,
    SourceSegment,
    SourceStatus,
    SourceVersion,
)


def concepts_query():
    """Entities whose claims cite segments of some course material, by lesson."""
    return (
        select(
            CourseMaterial.course_id,
            CourseMaterial.lesson_id,
            Entity.id,
            Entity.slug,
            Entity.canonical_name,
            func.count(distinct(Evidence.claim_id)).label("claims"),
        )
        .join(SourceVersion, SourceVersion.source_id == CourseMaterial.source_id)
        .join(SourceSegment, SourceSegment.source_version_id == SourceVersion.id)
        .join(Evidence, Evidence.segment_id == SourceSegment.id)
        .join(ClaimEntity, ClaimEntity.claim_id == Evidence.claim_id)
        .join(Entity, Entity.id == ClaimEntity.entity_id)
        .where(Entity.status.in_(("active", "proposed")))
        .group_by(CourseMaterial.course_id, CourseMaterial.lesson_id, Entity.id)
    )


async def lesson_fragments(
    db: AsyncSession, lessons: list[Lesson], course_id: uuid.UUID | None = None
) -> dict[uuid.UUID | None, set[uuid.UUID]]:
    """The fragments each lesson actually covers.

    Two ways to build a course, and both have to count. With one file per lesson the
    fragments are those of its ``course_materials``. With a course built from the
    chapters of a single document, the file hangs from the **course** and each lesson
    is a page range recorded in ``lesson_parts`` — looking only at the materials of the
    lesson left those courses showing nothing.
    """
    from kos.study import lessons as ls

    out: dict[uuid.UUID | None, set[uuid.UUID]] = {lsn.id: set() for lsn in lessons}
    rows = (
        await db.execute(
            select(CourseMaterial.lesson_id, SourceSegment.id)
            .join(SourceVersion, SourceVersion.source_id == CourseMaterial.source_id)
            .join(SourceSegment, SourceSegment.source_version_id == SourceVersion.id)
            .where(CourseMaterial.lesson_id.in_([lsn.id for lsn in lessons]))
        )
    ).all()
    for lesson_id, segment_id in rows:
        out[lesson_id].add(segment_id)
    for lsn in lessons:
        parts = await ls.parts_of(db, lsn.id)
        if parts:
            out[lsn.id].update(seg.id for seg in await ls.segments_of(db, parts))
    if course_id is not None:
        # materials of the whole course belong to no lesson: key None
        rows = (
            await db.execute(
                select(SourceSegment.id)
                .join(SourceVersion, SourceVersion.id == SourceSegment.source_version_id)
                .join(CourseMaterial, CourseMaterial.source_id == SourceVersion.source_id)
                .where(
                    CourseMaterial.course_id == course_id,
                    CourseMaterial.lesson_id.is_(None),
                )
            )
        ).all()
        if rows:
            out[None] = {r[0] for r in rows}
    return out


async def concepts_in(
    db: AsyncSession, by_lesson: dict[uuid.UUID | None, set[uuid.UUID]]
) -> tuple[list[dict[str, Any]], dict[str, dict[str, int]]]:
    """The concepts of those fragments, and the split by lesson.

    A claim is counted **once per scope**, not once per lesson: when two lessons read
    the same chapter of the same document, the module has that one claim, not two.
    """
    everything: set[uuid.UUID] = set()
    for segs in by_lesson.values():
        everything |= segs
    if not everything:
        return [], {}
    rows = (
        await db.execute(
            select(
                Evidence.segment_id,
                Entity.id,
                Entity.slug,
                Entity.canonical_name,
                Evidence.claim_id,
            )
            .join(ClaimEntity, ClaimEntity.claim_id == Evidence.claim_id)
            .join(Entity, Entity.id == ClaimEntity.entity_id)
            .where(Evidence.segment_id.in_(everything), Entity.status.in_(("active", "proposed")))
        )
    ).all()

    where_is: dict[uuid.UUID, list[uuid.UUID | None]] = {}
    for lesson_id, segs in by_lesson.items():
        for seg in segs:
            where_is.setdefault(seg, []).append(lesson_id)

    merged: dict[uuid.UUID, dict[str, Any]] = {}
    claims_of: dict[uuid.UUID, set[uuid.UUID]] = {}  # entity -> claims
    per_lesson_claims: dict[uuid.UUID, dict[uuid.UUID, set[uuid.UUID]]] = {}
    for segment_id, eid, slug, name, claim_id in rows:
        here = where_is.get(segment_id, [])
        if not here:
            continue
        merged.setdefault(eid, {"id": str(eid), "slug": slug, "name": name, "lessons": []})
        claims_of.setdefault(eid, set()).add(claim_id)
        for lesson_id in here:
            if lesson_id is None:
                continue
            if str(lesson_id) not in merged[eid]["lessons"]:
                merged[eid]["lessons"].append(str(lesson_id))
            per_lesson_claims.setdefault(lesson_id, {}).setdefault(eid, set()).add(claim_id)

    concepts = sorted(
        ({**e, "claims": len(claims_of[eid])} for eid, e in merged.items()),
        key=lambda e: (-e["claims"], e["name"]),
    )
    per_lesson = {
        str(lesson_id): {
            "concepts": len(by_entity),
            "claims": len({c for claims in by_entity.values() for c in claims}),
        }
        for lesson_id, by_entity in per_lesson_claims.items()
    }
    return concepts, per_lesson


def merge_concepts(rows) -> list[dict[str, Any]]:
    """One entry per concept, with the lessons it appears in. A concept cited in five
    lessons of a module is one concept, not five."""
    merged: dict[uuid.UUID, dict[str, Any]] = {}
    for row in rows:
        # the course query carries the course id first; the fragment one does not
        lesson_id, eid, slug, name, claims = row[-5:]
        e = merged.setdefault(
            eid, {"id": str(eid), "slug": slug, "name": name, "claims": 0, "lessons": []}
        )
        e["claims"] += claims
        if lesson_id and str(lesson_id) not in e["lessons"]:
            e["lessons"].append(str(lesson_id))
    return sorted(merged.values(), key=lambda e: (-e["claims"], e["name"]))


async def materials_of(
    db: AsyncSession,
    *,
    course_id: uuid.UUID | None = None,
    module_id: uuid.UUID | None = None,
    lesson_id: uuid.UUID | None = None,
    lessons: list[Lesson] | None = None,
) -> list[tuple[CourseMaterial | None, Source]]:
    """What a lesson, a module or a course is made of.

    Besides the sources attached to it, a lesson built from a chapter of a course-wide
    document is made of *that* document: without it the scope looked to have nothing to
    extract, and extraction is per source anyway, so extracting it covers every lesson
    that reads a piece of it. Those come back with no ``CourseMaterial`` row.
    """
    q = (
        select(CourseMaterial, Source)
        .join(Source, Source.id == CourseMaterial.source_id)
        .order_by(Source.title)
    )
    if lesson_id is not None:
        q = q.where(CourseMaterial.lesson_id == lesson_id)
    elif module_id is not None:
        q = q.join(Lesson, Lesson.id == CourseMaterial.lesson_id).where(
            Lesson.module_id == module_id
        )
    else:
        q = q.where(CourseMaterial.course_id == course_id)
    out: list[tuple[CourseMaterial | None, Source]] = list((await db.execute(q)).all())
    if course_id is None and lessons:  # a lesson or a module: add what its parts read
        from kos.study import lessons as ls

        seen = {s.id for _cm, s in out}
        for lsn in lessons:
            for part in await ls.parts_of(db, lsn.id):
                version = await db.get(SourceVersion, part.source_version_id)
                source = await db.get(Source, version.source_id) if version else None
                if source is not None and source.id not in seen:
                    seen.add(source.id)
                    out.append((None, source))
    return out


async def extraction_state(
    db: AsyncSession, pairs: list[tuple[CourseMaterial | None, Source]], *, estimate: bool = True
) -> dict[str, Any]:
    """Per material: is its text ready, has its knowledge been extracted, and what
    would the rest cost. The same source in two lessons is counted once."""
    items: list[dict[str, Any]] = []
    seen: set[uuid.UUID] = set()
    total = 0.0
    unknown_cost = False
    for cm, s in pairs:
        if s.id in seen:
            continue
        seen.add(s.id)
        version = await db.scalar(
            select(SourceVersion)
            .where(SourceVersion.source_id == s.id)
            .order_by(SourceVersion.created_at.desc())
        )
        ex = None
        if version is not None:
            ex = await db.scalar(
                select(KnowledgeExtraction)
                .where(KnowledgeExtraction.source_version_id == version.id)
                .order_by(KnowledgeExtraction.created_at.desc())
            )
        state = "none" if ex is None else ex.status
        row = {
            "source_id": str(s.id),
            "title": s.title,
            "kind": s.kind,
            "lesson_id": str(cm.lesson_id) if cm is not None and cm.lesson_id else None,
            "text_status": s.status,
            "extraction": state,
            "usd": None,
        }
        # Only what is pending costs anything: ready, and not already finished.
        if version is not None and s.status == SourceStatus.ready and state != "completed":
            after = ex.last_ordinal if ex is not None else -1
            if estimate:
                est = await kx.estimate(db, version.id, after)
                row["usd"] = est.get("cost_usd")
                if row["usd"] is None:
                    unknown_cost = True
                else:
                    total += row["usd"]
            row["pending"] = True
        else:
            row["pending"] = False
        items.append(row)
    return {
        "total": len(items),
        "text_ready": sum(1 for i in items if i["text_status"] == SourceStatus.ready),
        "extracted": sum(1 for i in items if i["extraction"] == "completed"),
        "pending": sum(1 for i in items if i["pending"]),
        "usd": None if unknown_cost else round(total, 4),
        "items": items,
    }
