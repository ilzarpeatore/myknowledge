"""Importing a bibliography from a reference manager (Zotero, Mendeley, EndNote…).

What arrives is a ``.bib`` or ``.ris`` file — or the ``.zip`` Zotero writes when the
export includes the attachments — and what comes out is, for every record:

* a study in **Estudios** (reusing the one with the same DOI, or the same title and
  year, instead of creating a duplicate; quality always stays «no evaluada»);
* its authors as people of the **Autores** library, in order (a name already there is
  reused, never duplicated);
* the attached PDF uploaded to the **Biblioteca** and linked to that study, with the
  same authors, so its fragments can be cited;
* the **referencias** already found in your documents that are that work (same DOI, or
  same first author, year and a compatible title) linked to the study.

Nothing is overwritten: a field is only filled when it is empty. ``dry_run`` answers
what an import would do without writing anything.
"""

import asyncio
import re
import unicodedata
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kos.evidence import service as ev
from kos.library import authors as auth
from kos.library import service as library
from kos.library.blobstore import LocalBlobStore, StagedFile, TooLarge
from kos.models import (
    AuditLog,
    Person,
    Publication,
    PublicationAuthor,
    Reference,
    Source,
)
from kos.references.bibfile import BibEntry, BibParseError, parse
from kos.references.parse import fold, surname_key

MAX_ATTACHMENTS = 500
MAX_ZIP_ENTRIES = 50_000
# Library sections an imported record goes to, by its type.
SECTION_BY_TYPE = {
    "article": "estudios",
    "conference": "estudios",
    "thesis": "estudios",
    "report": "articulos",
    "book": "libros",
    "chapter": "libros",
    "webpage": "recursos",
}
PDF_TYPES = {".pdf", ".epub", ".docx", ".pptx", ".md", ".txt", ".vtt", ".srt"}


class ImportError_(Exception):
    pass


@dataclass
class EntryOutcome:
    """What happened (or would happen) with one record of the file."""

    title: str
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    doi: str | None = None
    entry_type: str = "other"
    # new_study | existing_study | invalid
    study: str = "new_study"
    publication_id: str | None = None
    fields_filled: list[str] = field(default_factory=list)
    new_authors: list[str] = field(default_factory=list)
    linked_authors: int = 0
    # none | imported | duplicate | missing | too_large | unsupported | pending
    attachment: str = "none"
    attachment_name: str | None = None
    source_id: str | None = None
    linked_references: int = 0
    note: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "authors": self.authors,
            "year": self.year,
            "doi": self.doi,
            "entry_type": self.entry_type,
            "study": self.study,
            "publication_id": self.publication_id,
            "fields_filled": self.fields_filled,
            "new_authors": self.new_authors,
            "linked_authors": self.linked_authors,
            "attachment": self.attachment,
            "attachment_name": self.attachment_name,
            "source_id": self.source_id,
            "linked_references": self.linked_references,
            "note": self.note,
        }


# ---- the payload: a bibliography file, maybe inside a zip ------------------------------


@dataclass
class Payload:
    fmt: str  # bibtex | ris
    entries: list[BibEntry]
    bib_name: str | None = None
    zip_path: Path | None = None  # attachments live inside this zip
    members: dict[str, str] = field(default_factory=dict)  # normalised path -> zip name


def _is_zip(head: bytes) -> bool:
    return head.startswith(b"PK\x03\x04")


def _normalise_member(name: str) -> str:
    """A zip member or a path written in the file, comparable between the two."""
    name = name.replace("\\", "/").strip()
    parts = [p for p in name.split("/") if p not in ("", ".", "..")]
    return unicodedata.normalize("NFC", "/".join(parts)).lower()


def read_payload(path: Path, filename: str | None, max_bytes: int) -> Payload:
    """Read the uploaded file: a bibliography, or a zip holding one plus its files."""
    head = path.open("rb").read(4)
    if not _is_zip(head):
        if path.stat().st_size > max_bytes:
            raise ImportError_("el archivo es demasiado grande")
        try:
            fmt, entries = parse(path.read_bytes(), filename)
        except BibParseError as exc:
            raise ImportError_(str(exc)) from None
        return Payload(fmt=fmt, entries=entries, bib_name=filename)
    try:
        with zipfile.ZipFile(path) as z:
            infos = [i for i in z.infolist() if not i.is_dir()]
            if len(infos) > MAX_ZIP_ENTRIES:
                raise ImportError_("el zip tiene demasiados archivos")
            members = {_normalise_member(i.filename): i.filename for i in infos}
            bibs = [
                i
                for i in infos
                if i.filename.lower().endswith((".bib", ".bibtex", ".ris"))
                and i.file_size <= max_bytes
            ]
            if not bibs:
                raise ImportError_(
                    "el zip no contiene ningún archivo .bib o .ris"
                    " (exporta la colección de Zotero con «Exportar archivos»)"
                )
            # The shallowest one: Zotero writes it at the root, next to «files/».
            chosen = min(bibs, key=lambda i: (i.filename.count("/"), len(i.filename)))
            data = z.read(chosen)
            try:
                fmt, entries = parse(data, chosen.filename)
            except BibParseError as exc:
                raise ImportError_(str(exc)) from None
            return Payload(
                fmt=fmt,
                entries=entries,
                bib_name=PurePosixPath(chosen.filename).name,
                zip_path=path,
                members=members,
            )
    except zipfile.BadZipFile:
        raise ImportError_("el archivo comprimido está dañado") from None


def find_member(payload: Payload, wanted: str) -> str | None:
    """The zip member an entry's ``file`` path refers to: by path, else by file name."""
    if not payload.members:
        return None
    key = _normalise_member(wanted)
    if key in payload.members:
        return payload.members[key]
    base = PurePosixPath(key).name
    if not base:
        return None
    matches = [name for k, name in payload.members.items() if PurePosixPath(k).name == base]
    if len(matches) == 1:
        return matches[0]
    # Several files with that name: the one whose folder matches the written path.
    parent = PurePosixPath(key).parent.name
    narrowed = [n for n in matches if PurePosixPath(_normalise_member(n)).parent.name == parent]
    return narrowed[0] if len(narrowed) == 1 else None


# ---- matching what is already here ----------------------------------------------------


def title_key(title: str) -> str:
    return re.sub(r"\s+", " ", fold(title)).strip()[:120]


async def existing_publication(db: AsyncSession, entry: BibEntry) -> Publication | None:
    """The study already in Estudios that is this record: same DOI, or the same title
    (ignoring case, accents and punctuation) and year."""
    if entry.doi:
        if pub := await db.scalar(select(Publication).where(Publication.doi == entry.doi)):
            return pub
    key = title_key(entry.title)
    if len(key) < 3:
        return None
    prefix = entry.title.strip()[:40]
    like = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    candidates = (
        await db.scalars(
            select(Publication).where(Publication.title.ilike(f"{like}%", escape="\\")).limit(50)
        )
    ).all()
    for pub in candidates:
        if title_key(pub.title) == key and (entry.year is None or pub.year in (None, entry.year)):
            return pub
    return None


def entry_reference_keys(entry: BibEntry) -> list[str]:
    """The keys the reference scanner would have given this work («schoenfeld 2017»).

    A compound surname is tried both ways: in «González Badillo (2002)» the scanner
    only sees «Badillo», while a bibliography entry gives the whole surname."""
    if not (entry.authors and entry.year):
        return []
    stem = surname_key(author_surname(entry.authors[0])).split()
    if not stem:
        return []
    out: list[str] = []
    for word in dict.fromkeys([stem[0], stem[-1]]):
        base = f"{word} {entry.year}"
        out += [base] + [f"{base}{s}" for s in "abcdef"]
    return out


def author_surname(name: str) -> str:
    """The surname of an author however the file writes it: «Schoenfeld, Brad J.»,
    «Brad J. Schoenfeld» or «Schoenfeld BJ» (PubMed's shape) all give «Schoenfeld»."""
    name = " ".join((name or "").split())
    if "," in name:
        return name.split(",")[0]
    parts = name.split()
    if not parts:
        return ""
    if len(parts) >= 2 and re.fullmatch(r"[A-Z]{1,3}\.?", parts[-1]):
        return " ".join(parts[:-1])  # initials at the end: the rest is the surname
    return parts[-1]


def _same_title(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return True
    return fold(a)[:60] == fold(b)[:60]


async def link_references(db: AsyncSession, entry: BibEntry, pub: Publication) -> int:
    """Point at this study the references already found in your documents that are it."""
    found: list[Reference] = []
    if entry.doi:
        found += (
            await db.scalars(
                select(Reference).where(
                    Reference.doi == entry.doi, Reference.publication_id.is_(None)
                )
            )
        ).all()
    for key in entry_reference_keys(entry):
        ref = await db.scalar(
            select(Reference).where(Reference.key == key, Reference.publication_id.is_(None))
        )
        if ref is not None and ref not in found and _same_title(ref.title, entry.title):
            found.append(ref)
    for ref in found:
        ref.publication_id = pub.id
        if entry.doi and not ref.doi:
            ref.doi = entry.doi
        if not ref.title:
            ref.title = entry.title
    return len(found)


# ---- the import -----------------------------------------------------------------------

FILLABLE = ("year", "doi", "journal", "authors_text", "abstract", "url", "record_type")


def publication_fields(entry: BibEntry) -> dict[str, Any]:
    return {
        "title": entry.title,
        "year": entry.year,
        "doi": entry.doi,
        "journal": entry.journal or entry.publisher,
        "authors_text": "; ".join(entry.authors)[:5000] or None,
        "abstract": entry.abstract,
        "url": entry.url,
        "record_type": (entry.raw_type or entry.entry_type)[:60],
    }


async def set_publication_authors(
    db: AsyncSession, pub: Publication, names: list[str], *, role: str = "researcher"
) -> tuple[list[uuid.UUID], list[str]]:
    """Authors of a study as people of the Autores library, in order. An author
    already linked keeps its place. Returns (all author ids, names created)."""
    created: list[str] = []
    ids: list[uuid.UUID] = []
    for name in names[: auth.MAX_AUTHORS]:
        try:
            person, is_new = await auth.create(db, name, role)
        except auth.AuthorError:
            continue
        if is_new:
            created.append(person.name)
        if person.id not in ids:
            ids.append(person.id)
    existing = (
        await db.execute(
            select(PublicationAuthor.person_id, PublicationAuthor.position)
            .where(PublicationAuthor.publication_id == pub.id)
            .order_by(PublicationAuthor.position)
        )
    ).all()
    already = {pid for pid, _ in existing}
    position = len(existing)
    for pid in ids:
        if pid in already:
            continue
        db.add(PublicationAuthor(publication_id=pub.id, person_id=pid, position=position))
        position += 1
    await db.flush()
    return [pid for pid, _ in existing] + [i for i in ids if i not in already], created


async def study_authors(db: AsyncSession, publication_id: uuid.UUID) -> list[dict[str, str]]:
    rows = (
        await db.execute(
            select(Person)
            .join(PublicationAuthor, PublicationAuthor.person_id == Person.id)
            .where(PublicationAuthor.publication_id == publication_id)
            .order_by(PublicationAuthor.position)
        )
    ).all()
    return [{"id": str(p.id), "name": p.name, "role": p.role or ""} for (p,) in rows]


async def _import_attachment(
    db: AsyncSession,
    store: LocalBlobStore,
    payload: Payload,
    entry: BibEntry,
    pub: Publication,
    author_ids: list[uuid.UUID],
    max_bytes: int,
    outcome: EntryOutcome,
) -> None:
    """Upload the file attached to a record and link it to its study."""
    member = next((m for p in entry.files if (m := find_member(payload, p))), None)
    if member is None:
        outcome.attachment = "missing" if entry.files else "none"
        return
    name = PurePosixPath(member).name
    outcome.attachment_name = name
    if Path(name).suffix.lower() not in PDF_TYPES:
        outcome.attachment = "unsupported"
        return
    assert payload.zip_path is not None
    with zipfile.ZipFile(payload.zip_path) as z:
        info = z.getinfo(member)
        if info.file_size > max_bytes:
            outcome.attachment = "too_large"
            return

        async def chunks():
            with z.open(info) as fh:
                while data := await asyncio.to_thread(fh.read, 1024 * 1024):
                    yield data

        try:
            staged: StagedFile = await store.stage(chunks(), max_bytes)
        except TooLarge:
            outcome.attachment = "too_large"
            return
    section = SECTION_BY_TYPE.get(entry.entry_type, "recursos")
    try:
        result = await library.add_upload(
            db, store, staged, name, entry.title, section, origin="upload"
        )
    except library.UnsupportedFile:
        outcome.attachment = "unsupported"
        return
    source = result.source
    outcome.attachment = "duplicate" if result.duplicate else "imported"
    outcome.source_id = str(source.id)
    if source.publication_id is None:
        await ev.link_source(db, source, pub.id)
    if author_ids and not source.author_rows:
        await auth.set_authors(db, source, author_ids)
        await db.commit()


async def import_entry(
    db: AsyncSession,
    store: LocalBlobStore,
    payload: Payload,
    entry: BibEntry,
    *,
    import_files: bool,
    dry_run: bool,
    max_bytes: int,
) -> EntryOutcome:
    outcome = EntryOutcome(
        title=entry.title,
        authors=entry.authors,
        year=entry.year,
        doi=entry.doi,
        entry_type=entry.entry_type,
    )
    fields = publication_fields(entry)
    pub = await existing_publication(db, entry)
    if pub is not None:
        outcome.study = "existing_study"
        outcome.publication_id = str(pub.id)
        outcome.fields_filled = [f for f in FILLABLE if not getattr(pub, f) and fields.get(f)]
    if dry_run:
        outcome.new_authors = [n for n in entry.authors if not await auth.by_name(db, n)]
        outcome.linked_authors = len(entry.authors)
        if entry.files:
            member = next((m for p in entry.files if (m := find_member(payload, p))), None)
            outcome.attachment = "pending" if member and import_files else "missing"
            outcome.attachment_name = PurePosixPath(member or entry.files[0]).name
        return outcome

    if pub is None:
        try:
            pub = await ev.create(db, fields, metadata_source=payload.fmt[:20])
        except ev.DuplicateDOI as exc:
            pub = exc.existing
            outcome.study = "existing_study"
        except ev.EvidenceError as exc:
            outcome.study = "invalid"
            outcome.note = str(exc)
            return outcome
        outcome.publication_id = str(pub.id)
    elif outcome.fields_filled:
        await ev.update_fields(db, pub, {f: fields[f] for f in outcome.fields_filled})

    author_ids, created = await set_publication_authors(db, pub, entry.authors)
    outcome.linked_authors, outcome.new_authors = len(author_ids), created
    outcome.linked_references = await link_references(db, entry, pub)
    await db.commit()

    if import_files and payload.zip_path and entry.files:
        await _import_attachment(db, store, payload, entry, pub, author_ids, max_bytes, outcome)
    elif entry.files:
        outcome.attachment = "pending" if not import_files else "missing"
        outcome.attachment_name = PurePosixPath(entry.files[0]).name
    return outcome


async def run_import(
    db: AsyncSession,
    store: LocalBlobStore,
    path: Path,
    filename: str | None,
    *,
    import_files: bool = True,
    dry_run: bool = False,
    max_bytes: int = 200 * 1024 * 1024,
) -> dict[str, Any]:
    payload = read_payload(path, filename, max_bytes)
    outcomes: list[EntryOutcome] = []
    attachments = 0
    for entry in payload.entries:
        allow_file = import_files and attachments < MAX_ATTACHMENTS
        outcome = await import_entry(
            db,
            store,
            payload,
            entry,
            import_files=allow_file,
            dry_run=dry_run,
            max_bytes=max_bytes,
        )
        if outcome.attachment == "imported":
            attachments += 1
        outcomes.append(outcome)
    summary = {
        "format": payload.fmt,
        "file": payload.bib_name,
        "has_files": bool(payload.members),
        "dry_run": dry_run,
        "entries": len(outcomes),
        "new_studies": sum(1 for o in outcomes if o.study == "new_study"),
        "existing_studies": sum(1 for o in outcomes if o.study == "existing_study"),
        "invalid": sum(1 for o in outcomes if o.study == "invalid"),
        "new_authors": sorted({n for o in outcomes for n in o.new_authors}),
        "files_imported": sum(1 for o in outcomes if o.attachment == "imported"),
        "files_duplicate": sum(1 for o in outcomes if o.attachment == "duplicate"),
        "files_missing": sum(1 for o in outcomes if o.attachment == "missing"),
        "files_pending": sum(1 for o in outcomes if o.attachment == "pending"),
        "references_linked": sum(o.linked_references for o in outcomes),
        "items": [o.as_dict() for o in outcomes],
    }
    if not dry_run:
        db.add(
            AuditLog(
                actor="user",
                action="bibliography.imported",
                subject_table="publications",
                subject_id=None,
                after={k: v for k, v in summary.items() if k != "items"},
            )
        )
        await db.commit()
    return summary


async def source_studies(db: AsyncSession, person_id: uuid.UUID) -> list[dict[str, Any]]:
    """Studies a person has written (for the Autores page)."""
    rows = (
        await db.execute(
            select(Publication)
            .join(PublicationAuthor, PublicationAuthor.publication_id == Publication.id)
            .where(PublicationAuthor.person_id == person_id)
            .order_by(Publication.year.desc().nulls_last(), Publication.title)
        )
    ).all()
    return [
        {
            "id": str(p.id),
            "title": p.title,
            "year": p.year,
            "doi": p.doi,
            "sources": [
                {"id": str(s.id), "title": s.title}
                for s in (
                    await db.scalars(select(Source).where(Source.publication_id == p.id))
                ).all()
            ],
        }
        for (p,) in rows
    ]
