"""A whole course from its folder: one upload, and modules and lessons built from it.

The folder as you keep it on your disk is the structure::

    Curso de fuerza/
      01 Fundamentos/
        01 Introducción.pdf             -> lesson «Introducción»
        02 Adaptaciones neuronales.pdf  -> lesson «Adaptaciones neuronales»
      02 Programación/
        Clase 1 - Volumen/              -> lesson «Volumen» with all its files
          diapositivas.pdf
          grabación.mp4
      Bibliografía.pdf                  -> material of the whole course

* the top folder, when everything is inside one, gives the course its title;
* each first-level folder is a module; inside it, each file is a lesson, and each
  sub-folder is one lesson holding all its files (slides, video, notes…);
* files directly at the top are materials of the whole course — unless there are no
  folders at all: then each file is a lesson of a single module;
* ordering numbers («01 », «Módulo 3 - », «Clase 2.») order things but are dropped
  from the titles; «10» comes after «9».

It works the same from the browser's folder picker (the paths of the files) and from
a ``.zip`` of the folder. Nothing is created until the user has seen the plan.
"""

import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kos.models import (
    AuditLog,
    Course,
    CourseMaterial,
    CourseModule,
    Lesson,
    LessonPart,
    Source,
    SourceVersion,
)
from kos.study.lessons import part_kind

MAX_FILES = 2000
DOCUMENTS = {".pdf", ".docx", ".pptx", ".epub", ".md", ".markdown", ".txt"}
SUBTITLES = {".srt", ".vtt"}
MEDIA = {
    ".mp3",
    ".m4a",
    ".m4b",
    ".wav",
    ".ogg",
    ".flac",
    ".mp4",
    ".m4v",
    ".mov",
    ".mkv",
    ".webm",
    ".avi",
}
SUPPORTED = DOCUMENTS | SUBTITLES | MEDIA
# What file managers and zip tools leave behind.
JUNK_NAMES = {".ds_store", "thumbs.db", "desktop.ini", "icon\r"}
JUNK_DIRS = {"__macosx", ".git", ".svn", "@eadir"}

_PREFIX = re.compile(
    r"^\s*(?:(?:m[oó]dulo|tema|unidad|bloque|clase|lecci[oó]n|sesi[oó]n|parte|semana|d[ií]a|"
    r"module|lesson|class|unit|session|part|week|day)\s*)?"
    r"\d{1,3}(?:[.,]\d{1,3})?\s*(?:[-–—_.:)\]]+\s*|\s+)",
    re.IGNORECASE,
)


class CourseImportError(Exception):
    pass


def clean_title(name: str, *, is_file: bool = False) -> str:
    """«02 Adaptaciones_neuronales.pdf» → «Adaptaciones neuronales»."""
    stem = PurePosixPath(name).stem if is_file else name
    stem = stem.replace("_", " ").strip()
    stripped = _PREFIX.sub("", stem, count=1).strip(" -–—.")
    title = stripped or stem
    return re.sub(r"\s+", " ", title)[:300] or "Sin título"


def natural_key(name: str) -> list[Any]:
    folded = unicodedata.normalize("NFKD", name.lower())
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", folded)]


def kind_of(path: str) -> str:
    ext = PurePosixPath(path).suffix.lower()
    if ext in MEDIA:
        return "media"
    if ext in SUBTITLES:
        return "transcript"
    if ext in DOCUMENTS:
        return "document"
    return "unsupported"


def role_of(path: str) -> str:
    """The role a file plays in its lesson (CourseMaterial.role)."""
    ext = PurePosixPath(path).suffix.lower()
    name = PurePosixPath(path).stem.lower()
    if ext in SUBTITLES:
        return "transcript"
    if ext == ".pptx" or re.search(r"diapositiva|slides|presentaci", name):
        return "slides"
    if re.search(r"ejercicio|exercise|pr[aá]ctica|tarea", name):
        return "exercise"
    if re.search(r"apunte|notas|notes|resumen", name):
        return "notes"
    if re.search(r"lectura|reading|art[ií]culo", name):
        return "reading"
    return "material"


def _normal(path: str) -> str:
    parts = [p for p in path.replace("\\", "/").split("/") if p not in ("", ".", "..")]
    return "/".join(parts)


@dataclass
class PlanFile:
    path: str
    name: str
    kind: str
    size: int = 0
    role: str = "material"
    # the title the file gets in the library («Volumen — diapositivas»)
    source_title: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "name": self.name,
            "kind": self.kind,
            "size": self.size,
            "role": self.role,
            "source_title": self.source_title,
        }


@dataclass
class PlanLesson:
    title: str
    files: list[PlanFile] = field(default_factory=list)


@dataclass
class PlanModule:
    title: str
    lessons: list[PlanLesson] = field(default_factory=list)


@dataclass
class Plan:
    title: str
    modules: list[PlanModule] = field(default_factory=list)
    materials: list[PlanFile] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)

    def files(self) -> list[PlanFile]:
        return [
            *self.materials,
            *(f for m in self.modules for les in m.lessons for f in les.files),
        ]

    def as_dict(self) -> dict[str, Any]:
        files = self.files()
        media = [f for f in files if f.kind == "media"]
        return {
            "title": self.title,
            "modules": [
                {
                    "title": m.title,
                    "lessons": [
                        {"title": les.title, "files": [f.as_dict() for f in les.files]}
                        for les in m.lessons
                    ],
                }
                for m in self.modules
            ],
            "materials": [f.as_dict() for f in self.materials],
            "unsupported": self.unsupported,
            "ignored": self.ignored,
            "counts": {
                "modules": len(self.modules),
                "lessons": sum(len(m.lessons) for m in self.modules),
                "files": len(files),
                "bytes": sum(f.size for f in files),
                "media_files": len(media),
                "media_bytes": sum(f.size for f in media),
            },
        }


def plan(entries: list[tuple[str, int]], title: str | None = None) -> Plan:
    """The course a list of (relative path, size) would become."""
    if len(entries) > MAX_FILES:
        raise CourseImportError(f"demasiados archivos (máximo {MAX_FILES})")
    files: list[tuple[list[str], int, str]] = []
    out = Plan(title="")
    for raw, size in entries:
        path = _normal(raw)
        if not path:
            continue
        parts = path.split("/")
        low = [p.lower() for p in parts]
        if (
            any(p in JUNK_DIRS for p in low[:-1])
            or low[-1] in JUNK_NAMES
            or parts[-1].startswith((".", "~$"))
        ):
            out.ignored.append(path)
            continue
        if kind_of(path) == "unsupported":
            out.unsupported.append(path)
            continue
        files.append((parts, int(size or 0), path))
    if not files:
        raise CourseImportError(
            "no hay ningún archivo que se pueda usar (PDF, Word, PowerPoint, EPUB, texto,"
            " subtítulos, audio o vídeo)"
        )

    # Everything inside one top folder: that folder is the course.
    roots = {p[0] for p, _s, _x in files if len(p) > 1}
    loose_at_top = any(len(p) == 1 for p, _s, _x in files)
    root_title = None
    if len(roots) == 1 and not loose_at_top:
        root_title = next(iter(roots))
        files = [(p[1:], s, x) for p, s, x in files]
    out.title = (title or "").strip()[:300] or clean_title(root_title or "Curso importado")

    def pf(parts: list[str], size: int, path: str) -> PlanFile:
        return PlanFile(
            path=path, name=parts[-1], kind=kind_of(path), size=size, role=role_of(path)
        )

    has_folders = any(len(p) > 1 for p, _s, _x in files)
    if not has_folders:  # a flat folder: one module, one lesson per file
        module = PlanModule(title=out.title)
        for parts, size, path in sorted(files, key=lambda f: natural_key(f[0][-1])):
            module.lessons.append(
                PlanLesson(
                    title=clean_title(parts[-1], is_file=True), files=[pf(parts, size, path)]
                )
            )
        out.modules.append(module)
        return _name_sources(out)

    modules: dict[str, dict[str, Any]] = {}
    for parts, size, path in files:
        if len(parts) == 1:
            out.materials.append(pf(parts, size, path))
            continue
        mod = modules.setdefault(parts[0], {"loose": [], "folders": {}})
        if len(parts) == 2:
            mod["loose"].append((parts, size, path))
        else:  # a sub-folder (at any depth below) is one lesson with all its files
            mod["folders"].setdefault(parts[1], []).append((parts, size, path))
    out.materials.sort(key=lambda f: natural_key(f.name))
    for mod_name in sorted(modules, key=natural_key):
        mod = modules[mod_name]
        items: list[tuple[str, PlanLesson]] = []
        for parts, size, path in mod["loose"]:
            items.append(
                (
                    parts[-1],
                    PlanLesson(
                        title=clean_title(parts[-1], is_file=True), files=[pf(parts, size, path)]
                    ),
                )
            )
        for folder, entries_ in mod["folders"].items():
            lesson = PlanLesson(title=clean_title(folder))
            for parts, size, path in sorted(entries_, key=lambda f: natural_key("/".join(f[0]))):
                lesson.files.append(pf(parts, size, path))
            items.append((folder, lesson))
        items.sort(key=lambda it: natural_key(it[0]))
        out.modules.append(
            PlanModule(title=clean_title(mod_name), lessons=[les for _k, les in items])
        )
    return _name_sources(out)


def _name_sources(out: Plan) -> Plan:
    """The library title of each file: the lesson's when it is its only file, else the
    lesson's plus the file's («Volumen — diapositivas»)."""
    for f in out.materials:
        f.source_title = clean_title(f.name, is_file=True)
    for m in out.modules:
        for les in m.lessons:
            for f in les.files:
                own = clean_title(f.name, is_file=True)
                f.source_title = (les.title if len(les.files) == 1 else f"{les.title} — {own}")[
                    :500
                ]
    return out


async def build(
    db: AsyncSession,
    plan_data: dict[str, Any],
    sources: dict[str, uuid.UUID],
    *,
    teacher_person_id: uuid.UUID | None = None,
    discipline_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Create the course of a plan, linking each file (by its path) to the library
    source it became. Files without a source (failed uploads) are left out and
    reported."""
    title = (plan_data.get("title") or "").strip()[:300] or "Curso importado"
    course = Course(
        title=title,
        teacher_person_id=teacher_person_id,
        discipline_id=discipline_id,
        status="pending",
    )
    db.add(course)
    await db.flush()
    linked = missing = lessons_n = 0
    seen: set[tuple[uuid.UUID | None, uuid.UUID]] = set()
    to_part: list[tuple[uuid.UUID, int, uuid.UUID]] = []

    def link(lesson_id: uuid.UUID | None, f: dict[str, Any]) -> uuid.UUID | None:
        """Associates the file with the lesson, and says which source it was."""
        nonlocal linked, missing
        sid = sources.get(f.get("path", ""))
        if sid is None:
            missing += 1
            return None
        if (lesson_id, sid) in seen:
            return None
        seen.add((lesson_id, sid))
        db.add(
            CourseMaterial(
                course_id=course.id,
                lesson_id=lesson_id,
                source_id=sid,
                role=(f.get("role") or "material")[:20],
            )
        )
        linked += 1
        return sid

    for f in plan_data.get("materials") or []:
        link(None, f)
    for mi, m in enumerate(plan_data.get("modules") or []):
        module = CourseModule(
            course_id=course.id, position=mi, title=(m.get("title") or "Módulo")[:300]
        )
        db.add(module)
        await db.flush()
        for li, les in enumerate(m.get("lessons") or []):
            lesson = Lesson(
                module_id=module.id, position=li, title=(les.get("title") or "Lección")[:300]
            )
            db.add(lesson)
            await db.flush()
            lessons_n += 1
            for fi, f in enumerate(les.get("files") or []):
                sid = link(lesson.id, f)
                if sid is not None:
                    to_part.append((lesson.id, fi, sid))
    await db.flush()
    # The stretch of material each lesson covers. Without it the lesson knows its file
    # (``course_materials``) but not what to read: the comprehension reading and the
    # grading of «Explícalo con tus palabras» both ask for its parts, and a whole
    # imported course answered "no text in this material".
    parts_n = 0
    for lesson_id, pos, sid in to_part:
        v = await db.scalar(
            select(SourceVersion)
            .where(SourceVersion.source_id == sid)
            .order_by(SourceVersion.created_at.desc())
            .limit(1)
        )
        if v is None:  # the upload failed: there is nothing to read yet
            continue
        db.add(
            LessonPart(
                lesson_id=lesson_id,
                position=pos,
                source_version_id=v.id,
                kind=part_kind(v.mime),
            )
        )
        parts_n += 1
    await db.flush()
    from kos.library import sections

    for sid in {s for _l, s in seen}:
        await sections.add(db, sid, "cursos")
        if teacher_person_id is not None:
            source = await db.get(Source, sid)
            if source is not None and not source.author_rows:
                from kos.library import authors as auth

                await auth.set_authors(db, source, [teacher_person_id])
    db.add(
        AuditLog(
            actor="user",
            action="course.imported",
            subject_table="courses",
            subject_id=str(course.id),
            after={
                "modules": len(plan_data.get("modules") or []),
                "lessons": lessons_n,
                "materials": linked,
                "parts": parts_n,
                "missing": missing,
            },
        )
    )
    await db.commit()
    return {
        "course_id": str(course.id),
        "title": course.title,
        "modules": len(plan_data.get("modules") or []),
        "lessons": lessons_n,
        "materials_linked": linked,
        "lesson_parts": parts_n,
        "files_missing": missing,
    }
