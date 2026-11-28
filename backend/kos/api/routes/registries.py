"""Finding studies outside the library (PubMed, Semantic Scholar), bringing their
record in, and downloading the PDF when the article is open access (Unpaywall).

Nothing is saved by searching: the results are shown and the user decides which one
becomes a study. Methodological quality always starts as «no evaluada».
"""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from kos.api.deps import DbDep, SettingsDep, UserDep, with_contact
from kos.evidence import intake
from kos.evidence import registries as reg
from kos.evidence import service as ev
from kos.library.blobstore import get_store
from kos.models import Publication
from kos.references import service as refs

# Every route here may call a registry: the contact address is resolved first.
router = APIRouter(prefix="/api", tags=["registries"], dependencies=[Depends(with_contact)])

Source_ = Literal["pubmed", "semantic_scholar"]


def _fail(exc: Exception) -> None:
    code = (
        status.HTTP_503_SERVICE_UNAVAILABLE
        if isinstance(exc, reg.RegistryUnavailable)
        else status.HTTP_409_CONFLICT
        if isinstance(exc, reg.NotConfigured)
        else status.HTTP_400_BAD_REQUEST
    )
    raise HTTPException(code, str(exc)) from None


async def _pub(db, pub_id: uuid.UUID) -> Publication:
    pub = await db.get(Publication, pub_id)
    if pub is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "estudio no encontrado")
    return pub


@router.get("/registries/search")
async def search(
    db: DbDep,
    _: UserDep,
    q: Annotated[str, Query(min_length=3, max_length=300)],
    source: Source_ = "pubmed",
    limit: Annotated[int, Query(ge=1, le=reg.MAX_RESULTS)] = 10,
):
    """Search a registry. Each result says whether that study is already in Estudios
    (by DOI) so it is not added twice. Only the words you type are sent."""
    try:
        records = await reg.search(q, source, limit)
    except reg.RegistryError as exc:
        _fail(exc)
    out = []
    for r in records:
        known = await ev.by_doi(db, r.doi) if r.doi else None
        out.append(
            {
                **r.as_dict(),
                "publication_id": str(known.id) if known else None,
            }
        )
    return {"source": source, "query": q, "items": out}


class ImportIn(BaseModel):
    source: Source_
    external_id: str = Field(min_length=1, max_length=200)
    download_pdf: bool = False


@router.post("/registries/import", status_code=status.HTTP_201_CREATED)
async def import_record(body: ImportIn, db: DbDep, s: SettingsDep, _: UserDep):
    """Bring a result in as a study: its authors become people, and the references of
    your documents that are that work get linked. With ``download_pdf`` the open-access
    copy is downloaded and added to the Biblioteca, linked to the study."""
    try:
        record = await reg.fetch(body.source, body.external_id)
    except reg.RegistryError as exc:
        _fail(exc)
    if record is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "el buscador no conoce ese identificador")
    try:
        imported = await intake.import_record(db, record)
    except reg.RegistryError as exc:
        _fail(exc)
    out = {
        "publication_id": str(imported.publication.id),
        "created": imported.created,
        "new_authors": imported.new_authors,
        "references_linked": imported.linked_references,
        "title": imported.publication.title,
        "pdf": None,
        "pdf_error": None,
    }
    if body.download_pdf:
        url = record.pdf_url
        if not url and record.doi:
            try:
                oa = await reg.open_access(record.doi)
                url = oa.pdf_url
            except reg.RegistryError as exc:
                out["pdf_error"] = str(exc)
        if url:
            try:
                out["pdf"] = await intake.attach_open_access(
                    db, get_store(), imported.publication, url
                )
            except intake.DownloadError as exc:
                out["pdf_error"] = str(exc)
        elif not out["pdf_error"]:
            out["pdf_error"] = "no se encontró una copia de acceso abierto"
    return out


@router.get("/publications/{pub_id}/open-access")
async def open_access(pub_id: uuid.UUID, db: DbDep, _: UserDep):
    """Where there is a free legal copy of this study (Unpaywall). Only its DOI is
    sent, and only if you have set a contact address in the server's .env."""
    pub = await _pub(db, pub_id)
    if not pub.doi:
        raise HTTPException(status.HTTP_409_CONFLICT, "este estudio no tiene DOI")
    try:
        return (await reg.open_access(pub.doi)).as_dict()
    except reg.RegistryError as exc:
        _fail(exc)


class DownloadIn(BaseModel):
    url: str | None = Field(default=None, max_length=2000)


@router.post("/publications/{pub_id}/open-access/download")
async def download_open_access(pub_id: uuid.UUID, body: DownloadIn, db: DbDep, _: UserDep):
    """Download the free copy of this study into the Biblioteca, linked to it. Without
    ``url``, the one Unpaywall gives for its DOI."""
    pub = await _pub(db, pub_id)
    url = body.url
    if not url:
        if not pub.doi:
            raise HTTPException(status.HTTP_409_CONFLICT, "este estudio no tiene DOI")
        try:
            oa = await reg.open_access(pub.doi)
        except reg.RegistryError as exc:
            _fail(exc)
        url = oa.pdf_url
        if not url:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "no hay una copia de acceso abierto en PDF"
                + (f"; página del artículo: {oa.landing_url}" if oa.landing_url else ""),
            )
    try:
        return await intake.attach_open_access(db, get_store(), pub, url)
    except intake.DownloadError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None


class DoiLookupIn(BaseModel):
    title: str = Field(min_length=6, max_length=500)
    first_author: str | None = Field(default=None, max_length=300)
    year: int | None = Field(default=None, ge=1400, le=2200)


@router.post("/references/doi-lookup")
async def doi_lookup(body: DoiLookupIn, db: DbDep, _: UserDep):
    """The DOI Crossref gives for a title (and author and year), or nothing when no
    candidate matches well enough. Saves nothing."""
    try:
        guess = await reg.find_doi(body.title, body.first_author, body.year)
    except reg.RegistryError as exc:
        _fail(exc)
    if guess is None:
        return {"found": False}
    known = await ev.by_doi(db, guess.doi)
    return {
        "found": True,
        "doi": guess.doi,
        "title": guess.title,
        "year": guess.year,
        "authors_text": guess.authors_text,
        "similarity": guess.similarity,
        "publication_id": str(known.id) if known else None,
    }


@router.get("/references/fill-dois")
async def fill_dois_status(db: DbDep, s: SettingsDep, _: UserDep):
    """How many references have no DOI and could be looked up."""
    return {
        "pending": await refs.fill_dois_pending(db),
        "in_flight": await refs.fill_dois_in_flight(db),
        "max_per_run": refs.FILL_DOIS_MAX,
    }


@router.post("/references/fill-dois", status_code=status.HTTP_202_ACCEPTED)
async def fill_dois(db: DbDep, _: UserDep, limit: Annotated[int, Query(ge=1, le=200)] = 200):
    """Look for the DOI of the references that do not have one (Crossref, by author,
    year and title). A DOI is only written when the match is clear."""
    if await refs.fill_dois_in_flight(db):
        raise HTTPException(status.HTTP_409_CONFLICT, "ya se están buscando los DOI")
    job = refs.fill_dois_job(limit)
    db.add(job)
    await db.commit()
    return {"job_id": str(job.id), "checking": min(limit, await refs.fill_dois_pending(db))}
