"""Studies (publications), their link to sources, and the quote audit."""

import uuid
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, UploadFile, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import or_, select

from kos.api.deps import DbDep, UserDep
from kos.evidence import doi as doi_mod
from kos.evidence import service as ev
from kos.library import service as library
from kos.models import Claim, ClaimEntity, Entity, Publication

router = APIRouter(prefix="/api", tags=["evidence"])


def _fail(exc: Exception):
    if isinstance(exc, ev.DuplicateDOI):
        return JSONResponse(
            status_code=409,
            content={
                "detail": str(exc),
                "existing": {"id": str(exc.existing.id), "title": exc.existing.title},
            },
        )
    code = {
        doi_mod.InvalidDOI: 400,
        doi_mod.DOINotFound: 404,
        doi_mod.RegistryUnavailable: 502,
        ev.EvidenceError: 400,
    }.get(type(exc), 400)
    raise HTTPException(code, str(exc)) from None


async def _pub(db, pub_id: uuid.UUID) -> Publication:
    pub = await db.get(Publication, pub_id)
    if pub is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "estudio no encontrado")
    return pub


@router.get("/publications")
async def list_publications(db: DbDep, _: UserDep, q: str | None = Query(None, max_length=200)):
    stmt = select(Publication).order_by(Publication.year.desc().nulls_last(), Publication.title)
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Publication.title.ilike(like),
                Publication.authors_text.ilike(like),
                Publication.doi.ilike(like),
            )
        )
    return [await ev.summary(db, p) for p in (await db.scalars(stmt.limit(200))).all()]


class DOIIn(BaseModel):
    doi: str = Field(min_length=3, max_length=300)


@router.post("/publications/lookup")
async def lookup(body: DOIIn, db: DbDep, _: UserDep):
    """Preview Crossref metadata for a DOI without saving anything."""
    try:
        doi = doi_mod.normalize_doi(body.doi)
        existing = await ev.by_doi(db, doi)
        meta = await doi_mod.fetch(doi)
    except doi_mod.DOIError as exc:
        return _fail(exc)
    return {"metadata": meta.as_dict(), "existing_id": str(existing.id) if existing else None}


@router.post("/publications/from-doi", status_code=status.HTTP_201_CREATED)
async def create_from_doi(body: DOIIn, db: DbDep, _: UserDep):
    try:
        pub = await ev.create_from_doi(db, body.doi)
    except (doi_mod.DOIError, ev.EvidenceError) as exc:
        return _fail(exc)
    return await ev.summary(db, pub)


class PublicationIn(BaseModel):
    title: str = Field(min_length=1, max_length=2000)
    year: int | None = Field(default=None, ge=1500, le=2100)
    doi: str | None = Field(default=None, max_length=300)
    journal: str | None = Field(default=None, max_length=500)
    authors_text: str | None = Field(default=None, max_length=5000)
    abstract: str | None = Field(default=None, max_length=20000)
    url: str | None = Field(default=None, max_length=500)
    study_type: str | None = Field(default=None, max_length=100)
    design: str | None = Field(default=None, max_length=5000)
    population: str | None = Field(default=None, max_length=5000)
    sample_size: int | None = Field(default=None, ge=0)
    variables: str | None = Field(default=None, max_length=5000)
    results: str | None = Field(default=None, max_length=10000)
    limitations: str | None = Field(default=None, max_length=10000)


@router.post("/publications", status_code=status.HTTP_201_CREATED)
async def create_publication(body: PublicationIn, db: DbDep, _: UserDep):
    try:
        pub = await ev.create(db, body.model_dump(exclude_none=True))
    except (doi_mod.DOIError, ev.EvidenceError) as exc:
        return _fail(exc)
    return await ev.summary(db, pub)


@router.get("/publications/{pub_id}")
async def get_publication(pub_id: uuid.UUID, db: DbDep, _: UserDep):
    pub = await _pub(db, pub_id)
    out = await ev.summary(db, pub)
    claims = (
        await db.scalars(
            select(Claim).where(Claim.publication_id == pub.id).order_by(Claim.created_at)
        )
    ).all()
    out["claim_list"] = []
    for c in claims:
        ents = (
            await db.execute(
                select(Entity.slug, Entity.canonical_name)
                .join(ClaimEntity, ClaimEntity.entity_id == Entity.id)
                .where(ClaimEntity.claim_id == c.id)
            )
        ).all()
        out["claim_list"].append(
            {
                "id": str(c.id),
                "text": c.text,
                "claim_type": c.claim_type,
                "review_status": c.review_status,
                "origin": c.origin,
                "entities": [{"slug": s, "name": n} for s, n in ents],
            }
        )
    return out


class PublicationPatch(PublicationIn):
    title: str | None = Field(default=None, min_length=1, max_length=2000)
    methodological_quality: Literal["not_assessed", "low", "moderate", "high"] | None = None
    quality_notes: str | None = Field(default=None, max_length=10000)


@router.patch("/publications/{pub_id}")
async def patch_publication(pub_id: uuid.UUID, body: PublicationPatch, db: DbDep, _: UserDep):
    pub = await _pub(db, pub_id)
    try:
        await ev.update_fields(db, pub, body.model_dump(exclude_unset=True))
    except (doi_mod.DOIError, ev.EvidenceError) as exc:
        return _fail(exc)
    return await ev.summary(db, pub)


class SourcePublicationIn(BaseModel):
    publication_id: uuid.UUID | None


@router.put("/sources/{source_id}/publication")
async def link_source(source_id: uuid.UUID, body: SourcePublicationIn, db: DbDep, _: UserDep):
    source = await library.get_source(db, source_id)
    if source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "fuente no encontrada")
    try:
        changed = await ev.link_source(db, source, body.publication_id)
    except ev.EvidenceError as exc:
        return _fail(exc)
    return {
        "publication_id": str(body.publication_id) if body.publication_id else None,
        "claims_changed": changed,
    }


@router.get("/evidence/audit")
async def quote_audit(db: DbDep, _: UserDep):
    return await ev.audit_quotes(db)


@router.get("/publications/{pub_id}/impact")
async def publication_impact(pub_id: uuid.UUID, db: DbDep, _: UserDep):
    """Who cites this study in your library (its bibliographic reference, by source)
    and which claims of teachers or books it supports or contradicts (checks)."""
    from sqlalchemy import func

    from kos.models import Claim, ClaimCheck, Person, Reference, ReferenceMention, Source

    pub = await db.get(Publication, pub_id)
    if pub is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "estudio no encontrado")
    cited = (
        await db.execute(
            select(Source.id, Source.title, func.count(ReferenceMention.id))
            .join(ReferenceMention, ReferenceMention.source_id == Source.id)
            .join(Reference, Reference.id == ReferenceMention.reference_id)
            .where(Reference.publication_id == pub_id)
            .group_by(Source.id, Source.title)
            .order_by(func.count(ReferenceMention.id).desc())
        )
    ).all()
    study_claims = select(Claim.id).where(Claim.publication_id == pub_id)
    rows = (
        await db.execute(
            select(ClaimCheck, Claim)
            .join(Claim, Claim.id == ClaimCheck.claim_id)
            .where(ClaimCheck.study_claim_id.in_(study_claims), ClaimCheck.status != "rejected")
            .order_by(ClaimCheck.verdict)
        )
    ).all()
    checks = []
    for ck, c in rows:
        person = await db.get(Person, c.attributed_person_id) if c.attributed_person_id else None
        checks.append(
            {
                "id": str(ck.id),
                "verdict": ck.verdict,
                "status": ck.status,
                "claim": {"id": str(c.id), "text": c.text},
                "person": {"id": str(person.id), "name": person.name} if person else None,
            }
        )
    return {
        "cited_in": [{"id": str(i), "title": t, "mentions": n} for i, t, n in cited],
        "checks": checks,
    }


@router.post("/publications/import")
async def import_bibliography(file: UploadFile, db: DbDep, _: UserDep):
    """Studies from a bibliography export (.bib or .ris, e.g. from Zotero). An entry
    whose DOI, or title and year, is already a study is skipped; references in your
    library that point to the same work are linked to the new study."""
    from kos.evidence import bibfile
    from kos.models import Reference

    data = await file.read(10 * 1024 * 1024 + 1)
    if len(data) > 10 * 1024 * 1024:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "máximo 10 MB")
    text = data.decode("utf-8", errors="replace")
    entries = bibfile.parse(file.filename or "", text)
    if not entries:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "no se encontró ninguna entrada (¿es un .bib o .ris?)"
        )
    created, existing, linked, errors = 0, 0, 0, []
    for e in entries:
        try:
            if e.get("doi") and await ev.by_doi(db, e["doi"]):
                existing += 1
                continue
            same = await db.scalar(
                select(Publication.id).where(
                    Publication.title.ilike(e["title"]), Publication.year == e.get("year")
                )
            )
            if same:
                existing += 1
                continue
            pub = await ev.create(db, e, metadata_source="import")
            created += 1
            # the same work cited in your library: by DOI, or by first author and year
            conds = []
            if pub.doi:
                conds.append(Reference.doi == pub.doi)
            if pub.year and pub.authors_text:
                first = pub.authors_text.split(";")[0].split(",")[0].strip().split()[-1]
                conds.append(
                    (Reference.year == pub.year) & Reference.first_author.ilike(f"%{first}%")
                )
            if not conds:
                await db.commit()
                continue
            refs = select(Reference).where(Reference.publication_id.is_(None), or_(*conds))
            for r in (await db.scalars(refs)).all():
                r.publication_id = pub.id
                linked += 1
            await db.commit()
        except (ev.EvidenceError, ValueError) as exc:
            await db.rollback()
            errors.append(f"{e['title'][:80]}: {exc}"[:200])
    return {
        "entries": len(entries),
        "created": created,
        "existing": existing,
        "linked_references": linked,
        "errors": errors[:20],
    }
