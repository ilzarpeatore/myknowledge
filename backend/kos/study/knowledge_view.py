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


def merge_concepts(rows) -> list[dict[str, Any]]:
    """One entry per concept, with the lessons it appears in. A concept cited in five
    lessons of a module is one concept, not five."""
    merged: dict[uuid.UUID, dict[str, Any]] = {}
    for _course_id, lesson_id, eid, slug, name, claims in rows:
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
) -> list[tuple[CourseMaterial, Source]]:
    """The materials of a lesson, of every lesson of a module, or of a whole course
    (course-wide materials included)."""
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
    return list((await db.execute(q)).all())


async def extraction_state(
    db: AsyncSession, pairs: list[tuple[CourseMaterial, Source]], *, estimate: bool = True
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
            "lesson_id": str(cm.lesson_id) if cm.lesson_id else None,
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
