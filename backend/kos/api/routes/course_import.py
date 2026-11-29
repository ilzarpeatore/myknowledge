"""Importing a whole course from its folder (or a .zip of it).

From the browser the flow has three steps, so every file travels in its own request
(with its own progress, and a failure does not lose the rest):

1. ``POST /api/courses/import/plan`` with the paths of the folder's files: what the
   course would be (modules, lessons, what is left out). Nothing is written.
2. each file is uploaded as usual (``POST /api/sources``); a file already in the
   library comes back as that source, without storing it twice;
3. ``POST /api/courses/import/build`` with the plan and which source each path became:
   the course, its modules and lessons, and each file linked to its lesson.

``POST /api/imports/course`` does the same from a ``.zip`` in one request (useful on a
phone, where the browser cannot pick a folder).
"""

import asyncio
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, UploadFile, status
from pydantic import BaseModel, Field

from kos.api.deps import DbDep, SettingsDep, UserDep
from kos.library import authors as auth
from kos.library import service as library
from kos.library.blobstore import CHUNK, TooLarge, get_store
from kos.models import Discipline, Source
from kos.study import course_import as ci

router = APIRouter(prefix="/api", tags=["course-import"])

ZIP_MAX_ENTRIES = 5000


class PathIn(BaseModel):
    path: str = Field(min_length=1, max_length=1000)
    size: int = Field(default=0, ge=0)


class PlanIn(BaseModel):
    paths: list[PathIn] = Field(max_length=ci.MAX_FILES)
    title: str | None = Field(default=None, max_length=300)


@router.post("/courses/import/plan")
async def plan_course(body: PlanIn, _: UserDep):
    """What a folder would become as a course. Saves nothing."""
    try:
        return ci.plan([(p.path, p.size) for p in body.paths], body.title).as_dict()
    except ci.CourseImportError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None


class TeacherIn(BaseModel):
    id: uuid.UUID | None = None
    name: str | None = Field(default=None, max_length=300)


class BuildIn(BaseModel):
    plan: dict[str, Any]
    sources: dict[str, uuid.UUID] = Field(default_factory=dict)
    teacher: TeacherIn | None = None
    discipline_id: uuid.UUID | None = None


async def _teacher(db, t: TeacherIn | None) -> uuid.UUID | None:
    if t is None or not (t.id or (t.name or "").strip()):
        return None
    try:
        ids = await auth.resolve(db, [{"id": str(t.id)} if t.id else {"name": t.name}], "teacher")
    except auth.AuthorError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    return ids[0] if ids else None


async def _discipline(db, discipline_id: uuid.UUID | None) -> uuid.UUID | None:
    if discipline_id and await db.get(Discipline, discipline_id) is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "rama no encontrada")
    return discipline_id


@router.post("/courses/import/build", status_code=status.HTTP_201_CREATED)
async def build_course(body: BuildIn, db: DbDep, _: UserDep):
    """Create the course of a plan, linking each path to the source it became."""
    modules = body.plan.get("modules")
    if not isinstance(modules, list) or len(modules) > 500:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "plan no válido")
    for sid in set(body.sources.values()):
        if await db.get(Source, sid) is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "alguna fuente no existe")
    teacher = await _teacher(db, body.teacher)
    discipline = await _discipline(db, body.discipline_id)
    return await ci.build(
        db, body.plan, dict(body.sources), teacher_person_id=teacher, discipline_id=discipline
    )


@router.post("/imports/course")
async def import_course_zip(
    file: UploadFile,
    db: DbDep,
    s: SettingsDep,
    _: UserDep,
    dry_run: Annotated[bool, Form()] = True,
    title: Annotated[str | None, Form(max_length=300)] = None,
    teacher: Annotated[str | None, Form(max_length=300)] = None,
    discipline_id: Annotated[uuid.UUID | None, Form()] = None,
):
    """A course from a ``.zip`` of its folder. ``dry_run`` (the default) only says what
    it would create. Each file is stored like any upload (the same file is never
    stored twice) and linked to its lesson."""
    store = get_store()

    async def chunks():
        while data := await file.read(CHUNK):
            yield data

    try:
        staged = await store.stage(chunks(), s.max_upload_mb * 1024 * 1024)
    except TooLarge:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE, f"supera el límite de {s.max_upload_mb} MB"
        ) from None
    try:
        if not staged.head.startswith(b"PK\x03\x04"):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "no es un archivo .zip")
        try:
            zf = zipfile.ZipFile(Path(staged.path))
        except zipfile.BadZipFile:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "el .zip está dañado") from None
        with zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
            if len(infos) > ZIP_MAX_ENTRIES:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST, "el .zip tiene demasiados archivos"
                )
            by_path = {ci._normal(i.filename): i for i in infos}
            try:
                plan = ci.plan([(p, i.file_size) for p, i in by_path.items()], title)
            except ci.CourseImportError as exc:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
            data = plan.as_dict()
            if dry_run:
                return {"dry_run": True, "plan": data}
            teacher_id = await _teacher(db, TeacherIn(name=teacher) if teacher else None)
            discipline = await _discipline(db, discipline_id)
            sources: dict[str, uuid.UUID] = {}
            failed: list[dict[str, str]] = []
            max_bytes = s.max_upload_mb * 1024 * 1024
            for f in plan.files():  # each file keeps its full path in the plan
                info = by_path.get(f.path)
                if info is None:
                    failed.append({"path": f.path, "error": "no está en el .zip"})
                    continue

                async def member(info=info):
                    with zf.open(info) as fh:
                        while piece := await asyncio.to_thread(fh.read, CHUNK):
                            yield piece

                try:
                    one = await store.stage(member(), max_bytes)
                except TooLarge:
                    failed.append({"path": f.path, "error": "demasiado grande"})
                    continue
                try:
                    result = await library.add_upload(
                        db, store, one, PurePosixPath(f.path).name, f.source_title, "cursos"
                    )
                except library.UnsupportedFile as exc:
                    failed.append({"path": f.path, "error": str(exc)})
                    continue
                sources[f.path] = result.source.id
            if discipline:
                from kos.library import disciplines as disc

                for sid in set(sources.values()):
                    src = await library.get_source(db, sid)
                    current = [r.discipline_id for r in src.discipline_rows]
                    if discipline not in current:
                        await disc.set_disciplines(db, src, [*current, discipline])
                await db.commit()
            built = await ci.build(
                db, data, sources, teacher_person_id=teacher_id, discipline_id=discipline
            )
            return {"dry_run": False, "plan": data, **built, "failed": failed}
    finally:
        staged.discard()
