"""The knowledge of a lesson, a module or a course, and starting its extraction.

Reading it costs nothing: it is the same claims grouped three ways (see
``kos.study.knowledge_view``). Starting it queues the per-source job that already
exists, once per material that has text and is not done yet — the alternative was
clicking 98 times in the library, one source at a time.
"""

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from kos.ai.calibration import note_estimate
from kos.api.deps import DbDep, UserDep
from kos.knowledge import extraction as kx
from kos.knowledge.pages import BODY_MAX, MAX_PROPOSALS
from kos.models import (
    AuditLog,
    Course,
    CourseMaterial,
    CourseModule,
    KnowledgeExtraction,
    Lesson,
    ModulePageRevision,
    SourceStatus,
    SourceVersion,
)
from kos.study import knowledge_view as kv
from kos.study import module_pages as mp

router = APIRouter(prefix="/api", tags=["course-knowledge"])

Scope = Literal["lesson", "module", "course"]


def _404(what: str) -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, f"{what} no encontrado")


async def _resolve(db, scope: Scope, ident: uuid.UUID):
    """(title, course, lessons of the scope, filter kwargs)."""
    if scope == "lesson":
        lesson = await db.get(Lesson, ident)
        if lesson is None:
            raise _404("lección")
        module = await db.get(CourseModule, lesson.module_id)
        course = await db.get(Course, module.course_id) if module else None
        return lesson.title, course, [lesson], {"lesson_id": ident}
    if scope == "module":
        module = await db.get(CourseModule, ident)
        if module is None:
            raise _404("módulo")
        course = await db.get(Course, module.course_id)
        lessons = list(
            (
                await db.scalars(
                    select(Lesson).where(Lesson.module_id == ident).order_by(Lesson.position)
                )
            ).all()
        )
        return module.title, course, lessons, {"module_id": ident}
    course = await db.get(Course, ident)
    if course is None:
        raise _404("curso")
    lessons = list(
        (
            await db.scalars(
                select(Lesson)
                .join(CourseModule, CourseModule.id == Lesson.module_id)
                .where(CourseModule.course_id == ident)
                .order_by(CourseModule.position, Lesson.position)
            )
        ).all()
    )
    return course.title, course, lessons, {"course_id": ident}


async def _knowledge(db, scope: Scope, ident: uuid.UUID, estimate: bool) -> dict[str, Any]:
    title, course, lessons, where = await _resolve(db, scope, ident)
    if scope == "course":
        # Everything hanging from the course, materials of the course included
        rows = (
            await db.execute(
                kv.concepts_query().where(CourseMaterial.course_id == where["course_id"])
            )
        ).all()
    else:
        # By fragment, so a lesson built from a chapter of a course-wide document counts
        rows = await kv.concepts_in(db, await kv.lesson_fragments(db, lessons))
    concepts = kv.merge_concepts(rows)

    # The same split the lists need: the whole scope, and each lesson on its own.
    per_lesson = {str(lsn.id): {"concepts": 0, "claims": 0} for lsn in lessons}
    for row in rows:
        lesson_id, _eid, _slug, _name, claims = row[-5:]
        entry = per_lesson.get(str(lesson_id)) if lesson_id else None
        if entry is not None:
            entry["concepts"] += 1
            entry["claims"] += claims

    pairs = await kv.materials_of(db, lessons=lessons, **where)
    return {
        "scope": scope,
        "id": str(ident),
        "title": title,
        "course": {"id": str(course.id), "title": course.title} if course else None,
        "concepts": concepts,
        "claims": sum(e["claims"] for e in concepts),
        "lessons": [
            {"id": str(lsn.id), "title": lsn.title, **per_lesson[str(lsn.id)]} for lsn in lessons
        ],
        "materials": await kv.extraction_state(db, pairs, estimate=estimate),
    }


@router.get("/lessons/{lesson_id}/knowledge")
async def lesson_knowledge(
    lesson_id: uuid.UUID, db: DbDep, _: UserDep, estimate: Annotated[bool, Query()] = True
):
    return await _knowledge(db, "lesson", lesson_id, estimate)


@router.get("/modules/{module_id}/knowledge")
async def module_knowledge(
    module_id: uuid.UUID, db: DbDep, _: UserDep, estimate: Annotated[bool, Query()] = True
):
    return await _knowledge(db, "module", module_id, estimate)


@router.get("/courses/{course_id}/knowledge")
async def course_knowledge(
    course_id: uuid.UUID,
    db: DbDep,
    _: UserDep,
    estimate: Annotated[bool, Query()] = False,
):
    """``estimate`` is off by default: costing a course means reading the segments of
    every material (98 on a real course), and the lists do not need it."""
    return await _knowledge(db, "course", course_id, estimate)


async def _start(db, scope: Scope, ident: uuid.UUID) -> dict[str, Any]:
    _title, _course, lessons, where = await _resolve(db, scope, ident)
    pairs = await kv.materials_of(db, lessons=lessons, **where)
    started: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    seen: set[uuid.UUID] = set()
    total = 0.0
    for _cm, s in pairs:
        if s.id in seen:
            continue
        seen.add(s.id)
        version = await db.scalar(
            select(SourceVersion)
            .where(SourceVersion.source_id == s.id)
            .order_by(SourceVersion.created_at.desc())
        )
        if version is None:
            skipped.append({"source_id": str(s.id), "title": s.title, "why": "sin contenido"})
            continue
        if s.status != SourceStatus.ready:
            skipped.append({"source_id": str(s.id), "title": s.title, "why": "texto sin procesar"})
            continue
        if await kx.in_flight(db, version.id):
            skipped.append({"source_id": str(s.id), "title": s.title, "why": "ya en curso"})
            continue
        done = await db.scalar(
            select(KnowledgeExtraction)
            .where(
                KnowledgeExtraction.source_version_id == version.id,
                KnowledgeExtraction.status == "completed",
            )
            .limit(1)
        )
        if done is not None:
            skipped.append({"source_id": str(s.id), "title": s.title, "why": "ya extraído"})
            continue
        ex, job = await kx.start(db, version, False)
        est = await kx.estimate(db, version.id, ex.last_ordinal)
        note_estimate(job, est)
        if est.get("cost_usd"):
            total += est["cost_usd"]
        started.append(
            {
                "source_id": str(s.id),
                "title": s.title,
                "job_id": str(job.id),
                "usd": est.get("cost_usd"),
            }
        )
    table = {"lesson": "lessons", "module": "course_modules", "course": "courses"}[scope]
    db.add(
        AuditLog(
            actor="user",
            action=f"{scope}.knowledge_extraction",
            subject_table=table,
            subject_id=str(ident),
            after={"started": len(started), "skipped": len(skipped), "usd": round(total, 4)},
        )
    )
    await db.commit()
    return {"started": started, "skipped": skipped, "usd": round(total, 4)}


@router.post("/lessons/{lesson_id}/knowledge-extraction", status_code=status.HTTP_202_ACCEPTED)
async def start_lesson_extraction(lesson_id: uuid.UUID, db: DbDep, _: UserDep):
    return await _start(db, "lesson", lesson_id)


@router.post("/modules/{module_id}/knowledge-extraction", status_code=status.HTTP_202_ACCEPTED)
async def start_module_extraction(module_id: uuid.UUID, db: DbDep, _: UserDep):
    return await _start(db, "module", module_id)


@router.post("/courses/{course_id}/knowledge-extraction", status_code=status.HTTP_202_ACCEPTED)
async def start_course_extraction(course_id: uuid.UUID, db: DbDep, _: UserDep):
    return await _start(db, "course", course_id)


# ---- the written page of a module -----------------------------------------------------
# The list of concepts says what a module touches; the page explains what it teaches as
# a whole. Written from the claims already extracted (short, cited) and never from the
# transcripts again: a module costs cents instead of re-reading gigabytes.


async def _module(db, module_id: uuid.UUID) -> CourseModule:
    m = await db.get(CourseModule, module_id)
    if m is None:
        raise _404("módulo")
    return m


async def _revision(db, m: CourseModule, revision_id: uuid.UUID) -> ModulePageRevision:
    r = await db.get(ModulePageRevision, revision_id)
    if r is None or r.module_id != m.id:
        raise _404("versión")
    return r


@router.get("/modules/{module_id}/page")
async def module_page(module_id: uuid.UUID, db: DbDep, _: UserDep):
    return await mp.overview(db, await _module(db, module_id))


@router.get("/modules/{module_id}/page/estimate")
async def module_page_estimate(module_id: uuid.UUID, db: DbDep, _: UserDep):
    return await mp.estimate(db, await _module(db, module_id))


class PageIn(BaseModel):
    body: str = Field(max_length=BODY_MAX)
    # the version you edited: its citations are what the [n] marks refer to
    base_id: uuid.UUID | None = None


@router.put("/modules/{module_id}/page")
async def write_module_page(module_id: uuid.UUID, body: PageIn, db: DbDep, _: UserDep):
    m = await _module(db, module_id)
    base = await _revision(db, m, body.base_id) if body.base_id else None
    try:
        r = await mp.write(db, m, body.body, base)
    except mp.PageError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    await db.commit()
    return mp.out(r)


@router.post("/modules/{module_id}/page/generate", status_code=status.HTTP_202_ACCEPTED)
async def generate_module_page(module_id: uuid.UUID, db: DbDep, _: UserDep):
    m = await _module(db, module_id)
    if await mp.generating(db, m.id):
        raise HTTPException(status.HTTP_409_CONFLICT, "ya se está redactando la página")
    data = await mp.overview(db, m)
    if not data["can_generate"]:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"hacen falta al menos {mp.MIN_CLAIMS} afirmaciones del módulo para redactar su "
            "página: extrae primero el conocimiento de sus materiales",
        )
    if len(data["proposals"]) >= MAX_PROPOSALS:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "revisa o descarta las propuestas que ya tienes antes de pedir otra",
        )
    est = await mp.estimate(db, m)
    job = mp.page_job(m.id)
    note_estimate(job, est)
    db.add(job)
    await db.commit()
    return {"job_id": str(job.id), "estimate": est}


class AcceptIn(BaseModel):
    body: str | None = Field(default=None, max_length=BODY_MAX)


@router.post("/modules/{module_id}/page/{revision_id}/accept")
async def accept_module_page(
    module_id: uuid.UUID, revision_id: uuid.UUID, body: AcceptIn, db: DbDep, _: UserDep
):
    m = await _module(db, module_id)
    r = await _revision(db, m, revision_id)
    try:
        await mp.accept(db, r, body.body)
    except mp.PageError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    await db.commit()
    return mp.out(r)


@router.post("/modules/{module_id}/page/{revision_id}/reject")
async def reject_module_page(module_id: uuid.UUID, revision_id: uuid.UUID, db: DbDep, _: UserDep):
    m = await _module(db, module_id)
    r = await _revision(db, m, revision_id)
    try:
        await mp.reject(db, r)
    except mp.PageError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    await db.commit()
    return mp.out(r)
