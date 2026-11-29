import json
import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, HttpUrl
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from kos.ai.calibration import note_estimate
from kos.api.deps import DbDep, SettingsDep, UserDep
from kos.library import service
from kos.library.blobstore import CHUNK, TooLarge, get_store
from kos.models import (
    AuditLog,
    Job,
    JobStatus,
    SegmentTranslation,
    Source,
    SourceDiscipline,
    SourceKind,
    SourcePage,
    SourceSegment,
    SourceStatus,
    SourceVersion,
)

router = APIRouter(prefix="/api/sources", tags=["library"])


class VersionOut(BaseModel):
    id: uuid.UUID
    sha256: str
    original_filename: str | None
    mime: str
    size_bytes: int
    origin: str
    stored: bool = True  # False: the original is not on this server (re-upload it)
    page_count: int | None
    extractor: str | None
    extraction_info: dict | None
    extracted_at: datetime | None
    created_at: datetime


class SourceOut(BaseModel):
    id: uuid.UUID
    title: str
    kind: str
    status: SourceStatus
    language: str | None
    authors_text: str | None
    url: str | None
    notes: str | None
    publication_id: uuid.UUID | None = None
    sections: list[str] = []
    disciplines: list[dict[str, str]] = []  # branches: Nutrición, Biomecánica...
    authors: list[dict[str, str | None]] = []  # people of the Autores library, in order
    concepts: int | None = None  # concepts its claims are about (in lists only)
    # Why processing failed (from the last failed job), for failed sources only.
    error: str | None = None
    created_at: datetime
    versions: list[VersionOut]


class UploadOut(BaseModel):
    source: SourceOut
    duplicate: bool
    restored: bool = False  # the duplicate's missing original was put back


class SourceListOut(BaseModel):
    items: list[SourceOut]
    total: int


def _out(source: Source, error: str | None = None) -> SourceOut:
    out = SourceOut.model_validate(source, from_attributes=True)
    out.error = error
    store = get_store()
    for v in out.versions:
        v.stored = store.exists(store.key_for(v.sha256))
    out.sections = [r.section_key for r in source.section_rows]
    from kos.library.disciplines import out as discipline_out

    out.disciplines = discipline_out(source)
    from kos.library.authors import out as authors_out

    out.authors = authors_out(source)
    return out


async def _errors(db, sources) -> dict[uuid.UUID, str]:
    """Last failed job message for each failed source (by source or version id)."""
    failed = [s for s in sources if s.status == SourceStatus.failed]
    if not failed:
        return {}
    owner = {str(s.id): s.id for s in failed}
    owner |= {str(v.id): s.id for s in failed for v in s.versions}
    jobs = await db.scalars(
        select(Job)
        .where(
            Job.status == JobStatus.failed,
            Job.payload["source_id"].astext.in_(owner)
            | Job.payload["source_version_id"].astext.in_(owner),
        )
        .order_by(Job.created_at)
    )
    out: dict[uuid.UUID, str] = {}
    for j in jobs:
        key = j.payload.get("source_id") or j.payload.get("source_version_id")
        if key in owner and j.last_error:
            out[owner[key]] = j.last_error.removeprefix("PermanentJobError: ")[:500]
    return out


async def _get_or_404(db, source_id: uuid.UUID) -> Source:
    source = await service.get_source(db, source_id)
    if source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "source not found")
    return source


@router.post("", response_model=UploadOut)
async def upload(
    file: UploadFile,
    db: DbDep,
    s: SettingsDep,
    _: UserDep,
    title: Annotated[str | None, Form(max_length=500)] = None,
    section: Annotated[str | None, Form(max_length=40)] = None,
    disciplines: Annotated[list[str] | None, Form()] = None,
    authors: Annotated[str | None, Form(max_length=20000)] = None,
):
    """Upload a file. ``disciplines``: branch ids (repeat the field or comma-separate).
    ``authors``: JSON list of {"id": person id} or {"name": new or existing name}."""
    from kos.library import authors as auth
    from kos.library import disciplines as disc

    try:
        branch_ids = await disc.parse_ids(db, disciplines)
        author_items = json.loads(authors) if authors else []
        if not isinstance(author_items, list):
            raise ValueError
    except disc.DisciplineError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "lista de autores no válida") from None

    async def chunks():
        while data := await file.read(CHUNK):
            yield data

    store = get_store()
    try:
        staged = await store.stage(chunks(), s.max_upload_mb * 1024 * 1024)
    except TooLarge:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE, f"supera el límite de {s.max_upload_mb} MB"
        ) from None
    try:
        result = await service.add_upload(db, store, staged, file.filename, title, section)
    except service.UnsupportedFile as exc:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, str(exc)) from None
    if branch_ids:  # a duplicate keeps its branches and gains the new ones
        current = [r.discipline_id for r in result.source.discipline_rows]
        await disc.set_disciplines(db, result.source, list(dict.fromkeys(current + branch_ids)))
        await db.commit()
    if author_items:  # likewise, a duplicate keeps its authors and gains the new ones
        try:
            ids = await auth.resolve(db, author_items, _role_for(section))
        except auth.AuthorError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
        current = [r.person_id for r in result.source.author_rows]
        await auth.set_authors(db, result.source, list(dict.fromkeys(current + ids)))
        await db.commit()
    return UploadOut(
        source=_out(result.source), duplicate=result.duplicate, restored=result.restored
    )


def _role_for(section: str | None) -> str | None:
    """Role given to an author created while uploading, from the section."""
    return {
        "estudios": "researcher",
        "articulos": "researcher",
        "cursos": "teacher",
        "videos": "teacher",
        "audios": "teacher",
        "libros": "author",
        "manuales": "author",
    }.get(section or "")


class AuthorRef(BaseModel):
    id: str | None = None
    name: str | None = Field(default=None, max_length=300)


class YouTubeIn(BaseModel):
    url: str = Field(min_length=5, max_length=500)
    disciplines: list[str] = Field(default=[], max_length=20)
    authors: list[AuthorRef] = Field(default=[], max_length=50)


@router.post("/youtube", response_model=UploadOut)
async def add_youtube(body: YouTubeIn, db: DbDep, _: UserDep):
    """Register a YouTube video; the worker fetches its subtitles (or audio)."""
    from kos.library import disciplines as disc
    from kos.media import youtube

    try:
        branch_ids = await disc.parse_ids(db, body.disciplines)
    except disc.DisciplineError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    try:
        vid = youtube.video_id(body.url)
    except youtube.YouTubeError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    url = youtube.canonical_url(vid)
    existing = await db.scalar(select(Source).where(Source.url == url))
    if existing is not None:
        return UploadOut(source=_out(await _get_or_404(db, existing.id)), duplicate=True)
    source = Source(
        title=f"YouTube {vid}", kind=SourceKind.video, status=SourceStatus.uploaded, url=url
    )
    db.add(source)
    await db.flush()
    from kos.library import sections

    await sections.add(db, source.id, "videos")
    if branch_ids:
        db.add_all(SourceDiscipline(source_id=source.id, discipline_id=d) for d in branch_ids)
    if body.authors:
        from kos.library import authors as auth

        try:
            ids = await auth.resolve(db, [a.model_dump() for a in body.authors], "teacher")
        except auth.AuthorError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
        await db.refresh(source, ["author_rows"])
        await auth.set_authors(db, source, ids)
    db.add(youtube.job(source.id))
    db.add(
        AuditLog(
            actor="user",
            action="source.added",
            subject_table="sources",
            subject_id=str(source.id),
            after={"youtube": vid},
        )
    )
    await db.commit()
    return UploadOut(source=_out(await _get_or_404(db, source.id)), duplicate=False)


@router.get("", response_model=SourceListOut)
async def list_sources(
    db: DbDep,
    _: UserDep,
    q: Annotated[str | None, Query(max_length=200)] = None,
    status_filter: SourceStatus | None = None,
    include_archived: bool = False,
    section: Annotated[str | None, Query(max_length=40)] = None,
    discipline: uuid.UUID | None = None,
    author: uuid.UUID | None = None,
    sort: Literal["recent", "old", "title", "author"] = "recent",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    where = []
    if author:
        from kos.models import SourceAuthor

        where.append(
            Source.id.in_(select(SourceAuthor.source_id).where(SourceAuthor.person_id == author))
        )
    if discipline:
        from kos.library.disciplines import discipline_sources

        where.append(Source.id.in_(await discipline_sources(db, discipline)))
    if section:
        from kos.models import SourceSection

        where.append(
            Source.id.in_(
                select(SourceSection.source_id).where(SourceSection.section_key == section)
            )
        )
    if status_filter is not None:
        where.append(Source.status == status_filter)
    elif not include_archived:
        where.append(Source.status != SourceStatus.archived)
    if q:
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append(Source.title.ilike(f"%{escaped}%", escape="\\"))
    total = await db.scalar(select(func.count()).select_from(Source).where(*where))
    rows = await db.scalars(
        select(Source)
        .where(*where)
        .options(selectinload(Source.versions))
        .order_by(*_order(sort))
        .limit(limit)
        .offset(offset)
    )
    rows = list(rows)
    errors = await _errors(db, rows)
    counts = await _concept_counts(db, [r.id for r in rows])
    out = []
    for r in rows:
        o = _out(r, errors.get(r.id))
        o.concepts = counts.get(r.id, 0)
        out.append(o)
    return SourceListOut(items=out, total=total or 0)


def _order(sort: str):
    if sort == "old":
        return [Source.created_at]
    if sort == "title":
        return [func.lower(Source.title), Source.created_at.desc()]
    if sort == "author":  # sources without authors last
        return [
            Source.authors_text.is_(None),
            func.lower(Source.authors_text),
            Source.created_at.desc(),
        ]
    return [Source.created_at.desc()]


async def _concept_counts(db, ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    """How many concepts the claims citing each source are about."""
    if not ids:
        return {}
    from kos.models import ClaimEntity, Evidence, SourceSegment

    rows = await db.execute(
        select(SourceVersion.source_id, func.count(func.distinct(ClaimEntity.entity_id)))
        .join(SourceSegment, SourceSegment.source_version_id == SourceVersion.id)
        .join(Evidence, Evidence.segment_id == SourceSegment.id)
        .join(ClaimEntity, ClaimEntity.claim_id == Evidence.claim_id)
        .where(SourceVersion.source_id.in_(ids))
        .group_by(SourceVersion.source_id)
    )
    return dict(rows.all())


@router.get("/{source_id}", response_model=SourceOut)
async def get_source(source_id: uuid.UUID, db: DbDep, _: UserDep):
    source = await _get_or_404(db, source_id)
    return _out(source, (await _errors(db, [source])).get(source.id))


class SourcePatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=500)
    authors_text: str | None = Field(default=None, max_length=2000)
    language: str | None = Field(default=None, max_length=16)
    url: HttpUrl | None = None
    notes: str | None = Field(default=None, max_length=20000)


@router.patch("/{source_id}", response_model=SourceOut)
async def patch_source(source_id: uuid.UUID, body: SourcePatch, db: DbDep, _: UserDep):
    source = await _get_or_404(db, source_id)
    changes = body.model_dump(exclude_unset=True)
    if "url" in changes and changes["url"] is not None:
        changes["url"] = str(changes["url"])
    if changes.get("title") is None:
        changes.pop("title", None)
    await service.update_metadata(db, source, changes)
    return _out(await _get_or_404(db, source_id))


@router.post("/{source_id}/archive", response_model=SourceOut)
async def archive(source_id: uuid.UUID, db: DbDep, _: UserDep):
    await service.set_archived(db, await _get_or_404(db, source_id), True)
    return _out(await _get_or_404(db, source_id))


@router.get("/{source_id}/delete-preview")
async def delete_preview(source_id: uuid.UUID, db: DbDep, _: UserDep):
    """What deleting this source would remove (see kos.library.deletion)."""
    from kos.library.deletion import impact

    return await impact(db, await _get_or_404(db, source_id))


@router.delete("/{source_id}")
async def delete_source(source_id: uuid.UUID, db: DbDep, _: UserDep):
    """Delete an archived source for good (files and derived data)."""
    from kos.library.deletion import DeletionError, delete_source

    source = await _get_or_404(db, source_id)
    try:
        return {"deleted": True, **(await delete_source(db, get_store(), source))}
    except DeletionError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None


@router.post("/{source_id}/restore", response_model=SourceOut)
async def restore(source_id: uuid.UUID, db: DbDep, _: UserDep):
    await service.set_archived(db, await _get_or_404(db, source_id), False)
    return _out(await _get_or_404(db, source_id))


@router.get("/{source_id}/versions/{version_id}/file")
async def download(source_id: uuid.UUID, version_id: uuid.UUID, db: DbDep, _: UserDep):
    """Serve the untouched original. PDFs are shown inline in a sandbox; text is
    always served as plain text so it can never run as HTML."""
    source = await _get_or_404(db, source_id)
    version = next((v for v in source.versions if v.id == version_id), None)
    if version is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "version not found")
    path = get_store().path_for(version.storage_key)
    if not path.is_file():  # uploads are not in the backups: the user re-uploads it
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "el original no está en el servidor: vuelve a subir el mismo archivo para recuperarlo",
        )
    is_pdf = version.mime == "application/pdf"
    is_text = version.mime.startswith("text/") or version.mime == "application/x-subrip"
    if version.mime.startswith(("audio/", "video/")):
        # Played in the app's own <audio>/<video> element; byte ranges allow seeking.
        return FileResponse(
            path,
            media_type=version.mime,
            content_disposition_type="inline",
            filename=version.original_filename or version.sha256,
        )
    return FileResponse(
        path,
        media_type="application/pdf"
        if is_pdf
        else ("text/plain; charset=utf-8" if is_text else version.mime),
        filename=version.original_filename or f"{version.sha256}",
        content_disposition_type="inline" if is_pdf else "attachment",
        # Browsers refuse to render PDFs under a sandbox CSP, so only text gets it.
        headers=None if is_pdf else {"Content-Security-Policy": "sandbox; default-src 'none'"},
    )


@router.post("/{source_id}/reprocess", status_code=status.HTTP_202_ACCEPTED)
async def reprocess(source_id: uuid.UUID, db: DbDep, _: UserDep):
    source = await _get_or_404(db, source_id)
    try:
        await service.reprocess(db, source)
    except service.AlreadyProcessing:
        raise HTTPException(status.HTTP_409_CONFLICT, "ya se está procesando") from None
    except ValueError:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "restaura la fuente antes de reprocesarla"
        ) from None
    return {"queued": True}


@router.post("/{source_id}/refetch", status_code=status.HTTP_202_ACCEPTED)
async def refetch(source_id: uuid.UUID, db: DbDep, _: UserDep):
    """YouTube: download the video's captions (or audio) again."""
    source = await _get_or_404(db, source_id)
    try:
        await service.refetch_youtube(db, source)
    except service.AlreadyProcessing:
        raise HTTPException(status.HTTP_409_CONFLICT, "ya se está procesando") from None
    except service.CitedSegments:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "hay conocimiento que cita esta transcripción; volver a descargarla borraría esas "
            "citas (rechaza antes esas afirmaciones si son de la transcripción errónea)",
        ) from None
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    return {"queued": True}


class PageOut(BaseModel):
    page_no: int
    text: str


@router.get("/{source_id}/versions/{version_id}/pages/{page_no}", response_model=PageOut)
async def get_page(
    source_id: uuid.UUID, version_id: uuid.UUID, page_no: int, db: DbDep, _: UserDep
):
    """Extracted text of one page, as stored (segment offsets point into it)."""
    page = await db.scalar(
        select(SourcePage)
        .join(SourceVersion, SourceVersion.id == SourcePage.source_version_id)
        .where(
            SourceVersion.source_id == source_id,
            SourcePage.source_version_id == version_id,
            SourcePage.page_no == page_no,
        )
    )
    if page is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "page not found")
    return PageOut(page_no=page.page_no, text=page.text)


@router.get("/{source_id}/versions/{version_id}/transcript")
async def transcript(
    source_id: uuid.UUID,
    version_id: uuid.UUID,
    db: DbDep,
    _: UserDep,
    language: Annotated[str | None, Query(max_length=10)] = None,
):
    """Timed lines of an audio/video/subtitle version, for the player. With
    ``language``, each line comes back translated when its fragment has a translation
    (the original is kept: see kos.media.translate), keeping its timestamp."""
    source = await _get_or_404(db, source_id)
    if not any(v.id == version_id for v in source.versions):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "version not found")
    segs = (
        await db.scalars(
            select(SourceSegment)
            .where(SourceSegment.source_version_id == version_id)
            .order_by(SourceSegment.ordinal)
        )
    ).all()
    from kos.media.speakers import with_names

    names = await with_names(db, version_id)
    translated: dict[uuid.UUID, list[str]] = {}
    if language:
        rows = await db.scalars(
            select(SegmentTranslation).where(
                SegmentTranslation.segment_id.in_([s.id for s in segs]),
                SegmentTranslation.language == language,
            )
        )
        translated = {t.segment_id: list(t.lines or []) for t in rows}
    lines = []
    for seg in segs:
        tl = seg.loc_timeline or []
        own = translated.get(seg.id) or []
        for i, entry in enumerate(tl):
            off, ms = int(entry[0]), int(entry[1])
            # a third element is the speaker's label, when the voices were told apart
            label = entry[2] if len(entry) > 2 and isinstance(entry[2], str) else None
            end = tl[i + 1][0] if i + 1 < len(tl) else len(seg.text)
            # the translation has one line per cue, in the same order
            text = (own[i] if i < len(own) else seg.text[off:end]).strip()
            if text and not (lines and lines[-1]["t_ms"] == ms and lines[-1]["text"] == text):
                lines.append(
                    {
                        "t_ms": ms,
                        "text": text,
                        "segment_id": str(seg.id),
                        "speaker": label,
                        "speaker_name": names.get(label) if label else None,
                    }
                )
    return lines


# ---- reading it in another language --------------------------------------------------
# The transcript is the language of the audio and stays so: a citation has to be the
# source's own words. A translation is stored beside it, for reading only.


async def _version_or_404(db, source_id: uuid.UUID, version_id: uuid.UUID):
    source = await _get_or_404(db, source_id)
    version = next((v for v in source.versions if v.id == version_id), None)
    if version is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "version not found")
    return source, version


@router.get("/{source_id}/versions/{version_id}/translation")
async def translation_state(
    source_id: uuid.UUID,
    version_id: uuid.UUID,
    db: DbDep,
    _: UserDep,
    language: Annotated[str, Query(max_length=10)] = "es",
):
    """How much of this version is translated and what the rest would cost."""
    from kos.media import translate as tr

    await _version_or_404(db, source_id, version_id)
    if language not in tr.LANGUAGES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"idioma no admitido: {language}")
    return {
        **await tr.state(db, version_id, language),
        "estimate": await tr.estimate(db, version_id, language),
    }


class TranslateIn(BaseModel):
    language: str = Field(default="es", max_length=10)


@router.post("/{source_id}/versions/{version_id}/translation", status_code=status.HTTP_202_ACCEPTED)
async def start_translation(
    source_id: uuid.UUID, version_id: uuid.UUID, body: TranslateIn, db: DbDep, _: UserDep
):
    from kos.media import translate as tr

    _source, _version = await _version_or_404(db, source_id, version_id)
    if body.language not in tr.LANGUAGES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"idioma no admitido: {body.language}")
    if await tr.in_flight(db, version_id, body.language):
        raise HTTPException(status.HTTP_409_CONFLICT, "ya se está traduciendo")
    est = await tr.estimate(db, version_id, body.language)
    if est["segments"] == 0:
        raise HTTPException(status.HTTP_409_CONFLICT, "no queda nada por traducir")
    job = tr.translate_job(version_id, body.language)
    note_estimate(job, est)
    db.add(job)
    db.add(
        AuditLog(
            actor="user",
            action="source.translate",
            subject_table="source_versions",
            subject_id=str(version_id),
            after={"language": body.language, "segments": est["segments"]},
        )
    )
    await db.commit()
    return {"job_id": str(job.id), "estimate": est}


# ---- who speaks (audio and video with several voices) ---------------------------------


@router.get("/{source_id}/versions/{version_id}/speakers")
async def get_speakers(source_id: uuid.UUID, version_id: uuid.UUID, db: DbDep, _: UserDep):
    """The voices of a recording, what telling them apart would cost, and whether it
    is already running."""
    from kos.media import speakers as sp

    source = await _get_or_404(db, source_id)
    if not any(v.id == version_id for v in source.versions):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "version not found")
    return {
        "speakers": await sp.cast(db, version_id),
        "estimate": await sp.estimate(db, version_id),
        "in_flight": await sp.in_flight(db, version_id),
    }


@router.post("/{source_id}/versions/{version_id}/speakers", status_code=status.HTTP_202_ACCEPTED)
async def detect_speakers(source_id: uuid.UUID, version_id: uuid.UUID, db: DbDep, _: UserDep):
    """Tell apart who speaks, line by line, from the words of the transcript. The
    voices come out unnamed: you name them (and link them to an author)."""
    from kos.media import speakers as sp

    source = await _get_or_404(db, source_id)
    if not any(v.id == version_id for v in source.versions):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "version not found")
    if await sp.in_flight(db, version_id):
        raise HTTPException(status.HTTP_409_CONFLICT, "ya se está analizando quién habla")
    estimate = await sp.estimate(db, version_id)
    if not estimate["lines"]:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "esta fuente no tiene una transcripción con tiempos: transcríbela primero",
        )
    job = sp.job(version_id)
    note_estimate(job, estimate)
    db.add(job)
    db.add(
        AuditLog(
            actor="user",
            action="source.speakers_requested",
            subject_table="sources",
            subject_id=str(source_id),
            after={"version_id": str(version_id), "estimate": estimate},
        )
    )
    await db.commit()
    return {"job_id": str(job.id), "estimate": estimate}


class SpeakerPatch(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    role: str | None = Field(default=None, max_length=100)
    person_id: uuid.UUID | None = None


@router.patch("/{source_id}/speakers/{speaker_id}")
async def patch_speaker(
    source_id: uuid.UUID,
    speaker_id: uuid.UUID,
    body: SpeakerPatch,
    db: DbDep,
    _: UserDep,
):
    """Name a voice («P1» → «Ibon Suberbiola») and, if you want, link it to a person
    of Autores. From then on the fragments of that voice show the name."""
    from kos.models import SourceSpeaker

    await _get_or_404(db, source_id)
    speaker = await db.get(SourceSpeaker, speaker_id)
    if speaker is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "hablante no encontrado")
    version = await db.get(SourceVersion, speaker.source_version_id)
    if version is None or version.source_id != source_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "hablante no encontrado")
    from kos.media import speakers as sp

    fields = body.model_dump(exclude_unset=True)
    try:
        await sp.rename(
            db,
            speaker,
            name=fields.get("name"),
            role=fields.get("role"),
            person_id=fields.get("person_id"),
            link_person="person_id" in fields,
        )
    except sp.SpeakerError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    await db.commit()
    return {"speakers": await sp.cast(db, speaker.source_version_id)}


class DisciplinesIn(BaseModel):
    discipline_ids: list[str] = Field(max_length=20)


@router.put("/{source_id}/disciplines", response_model=SourceOut)
async def set_source_disciplines(source_id: uuid.UUID, body: DisciplinesIn, db: DbDep, _: UserDep):
    """Branches of a source (Nutrición, Biomecánica...): replaces the current ones."""
    from kos.library import disciplines as disc

    source = await _get_or_404(db, source_id)
    try:
        ids = await disc.parse_ids(db, body.discipline_ids)
    except disc.DisciplineError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    await disc.set_disciplines(db, source, ids)
    await db.commit()
    return _out(await _get_or_404(db, source_id))


class AuthorsIn(BaseModel):
    authors: list[AuthorRef] = Field(max_length=50)


@router.put("/{source_id}/authors", response_model=SourceOut)
async def set_source_authors(source_id: uuid.UUID, body: AuthorsIn, db: DbDep, _: UserDep):
    """Authors of a source, in order: existing people by id, new ones by name (a name
    that already exists is reused). Replaces the current ones."""
    from kos.library import authors as auth

    source = await _get_or_404(db, source_id)
    try:
        ids = await auth.resolve(
            db,
            [a.model_dump() for a in body.authors],
            _role_for(source.section_rows[0].section_key if source.section_rows else None),
        )
    except auth.AuthorError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    await auth.set_authors(db, source, ids)
    await db.commit()
    return _out(await _get_or_404(db, source_id))


class ReadItem(BaseModel):
    """One citable fragment as the in-app reader shows it."""

    segment_id: uuid.UUID
    ordinal: int
    page: int | None = None
    slide: int | None = None
    section: str | None = None
    t_start_ms: int | None = None
    speaker: str | None = None
    # kept after a reprocess because something still cites it: «texto anterior»
    superseded: bool = False
    text: str


class ReadOut(BaseModel):
    mime: str
    extractor: str | None = None
    markdown: bool  # the text uses Markdown headings and tables
    total: int
    offset: int
    items: list[ReadItem]
    pages: int | None = None
    slides: int | None = None


# The text uses Markdown headings and tables when Docling wrote it (DOCX, PPTX, EPUB
# and PDFs) or when the file itself is Markdown. Plain text and subtitles are shown
# as they are.
MARKDOWN_EXTRACTORS = ("docling", "docling-docx", "docling-pptx", "docling-epub")


def _is_markdown(version: SourceVersion) -> bool:
    return (version.extractor or "") in MARKDOWN_EXTRACTORS or version.mime == "text/markdown"


@router.get("/{source_id}/versions/{version_id}/read", response_model=ReadOut)
async def read_document(
    source_id: uuid.UUID,
    version_id: uuid.UUID,
    db: DbDep,
    _: UserDep,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 150,
):
    """The document's own text, fragment by fragment, for reading it inside the app.

    This is what Word, PowerPoint and EPUB files are read with (the PDF has its own
    viewer): each item is a citable fragment with its slide, page or section, so a
    citation opens exactly where it is and a highlight can be kept."""
    source = await _get_or_404(db, source_id)
    version = next((v for v in source.versions if v.id == version_id), None)
    if version is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "version not found")
    total = (
        await db.scalar(
            select(func.count())
            .select_from(SourceSegment)
            .where(SourceSegment.source_version_id == version_id)
        )
        or 0
    )
    rows = (
        await db.scalars(
            select(SourceSegment)
            .where(SourceSegment.source_version_id == version_id)
            .order_by(SourceSegment.ordinal)
            .offset(offset)
            .limit(limit)
        )
    ).all()
    slides = await db.scalar(
        select(func.max(SourceSegment.loc_slide)).where(
            SourceSegment.source_version_id == version_id
        )
    )
    return ReadOut(
        mime=version.mime,
        extractor=version.extractor,
        markdown=_is_markdown(version),
        total=total,
        offset=offset,
        pages=version.page_count,
        slides=slides,
        items=[
            ReadItem(
                segment_id=s.id,
                ordinal=s.ordinal,
                page=s.loc_page_start,
                slide=s.loc_slide,
                section=s.loc_section,
                t_start_ms=s.loc_t_start_ms,
                speaker=s.speaker,
                superseded=s.superseded_at is not None,
                text=s.text,
            )
            for s in rows
        ],
    )
