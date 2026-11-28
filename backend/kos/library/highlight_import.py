"""Importing the highlights of an e-reader: Kindle and Readwise.

Kindle writes a plain file, ``My Clippings.txt``, in the device's own language;
Readwise exports a CSV or a JSON. Both give the same thing: a book, the highlighted
text, the location the device uses («posición 2985-2986», «p. 196»), a note and when
it was made.

Each book is matched to a source of the library by title and author. Highlights of
books that are not there are only imported when the user asks for the book to be
created as a source without a file: a highlight always belongs to a source, so that
it shows up on its page and in «Subrayados».

Nothing is overwritten and importing the same export twice adds nothing: every
highlight carries a stable key (book, location and text).

The file is **external data**: only plain fields are read from it, with their lengths
capped, and none of it ever reaches a prompt as instructions.
"""

import asyncio
import csv
import hashlib
import io
import json
import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kos.models import (
    AuditLog,
    PdfAnnotation,
    Source,
    SourceKind,
    SourceStatus,
)

MAX_HIGHLIGHTS = 20_000
MAX_TEXT = 5000
MAX_FILE_BYTES = 64 * 1024 * 1024


class HighlightImportError(Exception):
    pass


@dataclass
class Clipping:
    """One highlight as the device wrote it."""

    book_title: str
    text: str
    book_author: str | None = None
    note: str | None = None
    location: str | None = None
    page: int | None = None
    highlighted_at: datetime | None = None
    origin: str = "kindle"

    @property
    def key(self) -> str:
        """Stable identity: the same highlight imported again is the same row."""
        raw = "\u001f".join([_fold(self.book_title), self.location or "", _fold(self.text)[:400]])
        return f"{self.origin}:{hashlib.sha256(raw.encode()).hexdigest()[:32]}"


def _fold(value: str) -> str:
    value = unicodedata.normalize("NFKD", (value or "").lower())
    value = "".join(c for c in value if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def _clean(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    value = "".join(c for c in value if c >= " " or c in "\n\t")
    value = re.sub(r"[ \t]+", " ", value).strip()
    return value[:limit] or None


# ---- Kindle «My Clippings.txt» ---------------------------------------------------------

SEPARATOR = re.compile(r"^={5,}\s*$", re.M)
# «- La subrayado en la página 196 | posición 2985-2986 | Añadido el …»
# «- Your Highlight on page 12 | Location 345-346 | Added on …»
_PAGE = re.compile(r"(?:p[áa]gina|page)\s+([0-9ivxlc]+)", re.I)
_LOCATION = re.compile(r"(?:posici[óo]n|location|posição|positionen?|seite)\s+([\d\-]+)", re.I)
_NOTE_KINDS = ("nota", "note", "notiz", "anotación", "anotacion")
_SKIP_KINDS = ("marcador", "bookmark", "lesezeichen", "signet")
MONTHS = {
    m: i + 1
    for i, names in enumerate(
        [
            ("enero", "january", "jan", "ene"),
            ("febrero", "february", "feb"),
            ("marzo", "march", "mar"),
            ("abril", "april", "apr", "abr"),
            ("mayo", "may"),
            ("junio", "june", "jun"),
            ("julio", "july", "jul"),
            ("agosto", "august", "aug", "ago"),
            ("septiembre", "september", "sep", "setiembre"),
            ("octubre", "october", "oct"),
            ("noviembre", "november", "nov"),
            ("diciembre", "december", "dec", "dic"),
        ]
    )
    for m in names
}
_DATE = re.compile(
    r"(\d{1,2})\s+de\s+([a-záéíóúñ]+)\s+de\s+(\d{4})|([a-z]+)\s+(\d{1,2}),?\s+(\d{4})", re.I
)
_TIME = re.compile(r"(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([ap]\.?\s?m\.?)?", re.I)
_TITLE_AUTHOR = re.compile(r"^(.*?)\s*\(([^()]{2,200})\)\s*$")


def _kindle_date(line: str) -> datetime | None:
    m = _DATE.search(line)
    if m is None:
        return None
    if m.group(1):
        day, month_name, year = m.group(1), m.group(2), m.group(3)
    else:
        day, month_name, year = m.group(5), m.group(4), m.group(6)
    month = MONTHS.get(_fold(month_name))
    if not month:
        return None
    hour = minute = second = 0
    if t := _TIME.search(line):
        hour, minute = int(t.group(1)), int(t.group(2))
        second = int(t.group(3) or 0)
        suffix = (t.group(4) or "").replace(".", "").replace(" ", "").lower()
        if suffix == "pm" and hour < 12:
            hour += 12
        elif suffix == "am" and hour == 12:
            hour = 0
    try:
        return datetime(int(year), month, int(day), hour, minute, second, tzinfo=UTC)
    except ValueError:
        return None


def _roman(value: str) -> int | None:
    numerals = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100}
    total = prev = 0
    for ch in reversed(value.lower()):
        if ch not in numerals:
            return None
        n = numerals[ch]
        total += -n if n < prev else n
        prev = max(prev, n)
    return total or None


def _page_of(line: str) -> int | None:
    m = _PAGE.search(line)
    if m is None:
        return None
    raw = m.group(1)
    return int(raw) if raw.isdigit() else _roman(raw)


def parse_kindle(text: str) -> list[Clipping]:
    out: list[Clipping] = []
    pending_notes: dict[tuple[str, str], str] = {}
    for block in SEPARATOR.split(text):
        lines = [line.strip("﻿ \t") for line in block.strip().split("\n")]
        lines = [line for line in lines if line.strip()]
        if len(lines) < 2:
            continue
        header, meta, body = lines[0], lines[1], "\n".join(lines[2:]).strip()
        if not meta.lstrip("-— ").strip():
            continue
        title, author = header, None
        if m := _TITLE_AUTHOR.match(header):
            title, author = m.group(1).strip(), m.group(2).strip()
        if not title or not body:
            continue
        kind = _fold(meta)
        if any(k in kind for k in _SKIP_KINDS):
            continue
        location = None
        if m := _LOCATION.search(meta):
            location = f"posición {m.group(1)}"
        page = _page_of(meta)
        if page is not None:
            location = f"p. {page}" + (f" · {location}" if location else "")
        clipping = Clipping(
            book_title=_clean(title, 500) or title[:500],
            book_author=_clean(author, 300),
            text=_clean(body, MAX_TEXT) or "",
            location=location,
            page=page,
            highlighted_at=_kindle_date(meta),
            origin="kindle",
        )
        if any(k in kind for k in _NOTE_KINDS):
            # A note sits right after the highlight it belongs to, at the same place.
            pending_notes[(_fold(title), location or "")] = clipping.text
            continue
        out.append(clipping)
        if len(out) >= MAX_HIGHLIGHTS:
            break
    for clipping in out:
        note = pending_notes.get((_fold(clipping.book_title), clipping.location or ""))
        if note:
            clipping.note = note
    return out


# ---- Readwise --------------------------------------------------------------------------

_READWISE_COLUMNS = {
    "text": ("highlight", "text"),
    "title": ("book title", "title", "document title"),
    "author": ("book author", "author"),
    "note": ("note", "notes"),
    "location": ("location", "position"),
    "date": ("highlighted at", "date", "created at", "highlighted_at"),
}


def _column(row: dict[str, Any], field_name: str) -> Any:
    for name in _READWISE_COLUMNS[field_name]:
        for key, value in row.items():
            if isinstance(key, str) and key.strip().lower() == name and value not in (None, ""):
                return value
    return None


def _iso_date(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _readwise_row(row: dict[str, Any], title: str | None = None, author: str | None = None):
    text = _clean(_column(row, "text"), MAX_TEXT)
    book = _clean(title or _column(row, "title"), 500)
    if not text or not book:
        return None
    location = _clean(str(_column(row, "location") or "") or None, 100)
    page = int(location) if location and location.isdigit() and len(location) <= 6 else None
    return Clipping(
        book_title=book,
        book_author=_clean(author or _column(row, "author"), 300),
        text=text,
        note=_clean(_column(row, "note"), MAX_TEXT),
        location=(f"posición {location}" if location else None),
        page=page,
        highlighted_at=_iso_date(_column(row, "date")),
        origin="readwise",
    )


def parse_readwise_csv(text: str) -> list[Clipping]:
    try:
        sample = text[:4096]
        dialect: Any = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    out: list[Clipping] = []
    for row in reader:
        clipping = _readwise_row(row)
        if clipping:
            out.append(clipping)
        if len(out) >= MAX_HIGHLIGHTS:
            break
    return out


def parse_readwise_json(data: Any) -> list[Clipping]:
    out: list[Clipping] = []
    books = data if isinstance(data, list) else data.get("books") or data.get("results") or []
    if isinstance(books, dict):
        books = [books]
    for book in books:
        if not isinstance(book, dict):
            continue
        highlights = book.get("highlights")
        if isinstance(highlights, list):
            title = _clean(book.get("title") or book.get("readable_title"), 500)
            author = _clean(book.get("author"), 300)
            for item in highlights:
                if isinstance(item, dict) and (c := _readwise_row(item, title, author)):
                    out.append(c)
        elif c := _readwise_row(book):
            out.append(c)
        if len(out) >= MAX_HIGHLIGHTS:
            break
    return out[:MAX_HIGHLIGHTS]


# ---- reading the uploaded file ---------------------------------------------------------


def decode(data: bytes) -> str:
    if len(data) > MAX_FILE_BYTES:
        raise HighlightImportError("el archivo es demasiado grande")
    for encoding in ("utf-8-sig", "utf-16", "latin-1"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, UnicodeError):
            continue
    raise HighlightImportError("no se pudo leer el archivo (¿no es texto?)")


def parse_file(data: bytes, filename: str | None = None) -> tuple[str, list[Clipping]]:
    """(format, highlights) of an export. The content decides, not the extension."""
    text = decode(data)
    stripped = text.lstrip()
    if stripped.startswith(("[", "{")):
        try:
            parsed = json.loads(stripped)
        except ValueError:
            raise HighlightImportError("el JSON no se pudo leer") from None
        clippings = parse_readwise_json(parsed)
        fmt = "readwise"
    elif SEPARATOR.search(text):
        clippings, fmt = parse_kindle(text), "kindle"
    else:
        first = stripped.split("\n", 1)[0].lower()
        if "highlight" in first or "text" in first:
            clippings, fmt = parse_readwise_csv(text), "readwise"
        else:
            raise HighlightImportError(
                "no se reconoce el archivo: se admiten «My Clippings.txt» de Kindle y"
                " exportaciones de Readwise (CSV o JSON)"
            )
    if not clippings:
        raise HighlightImportError("el archivo no contiene subrayados que se puedan leer")
    name = (filename or "").lower()
    if fmt == "kindle" and "readwise" in name:
        fmt = "readwise"
    return fmt, clippings


# ---- matching each book to a source ----------------------------------------------------


def _surnames(author: str | None) -> set[str]:
    return {w for w in _fold(author or "").split() if len(w) > 2}


async def load_sources(db: AsyncSession) -> list[Source]:
    """The library's live sources, read once per import."""
    return list(
        (
            await db.scalars(
                select(Source).where(Source.status != SourceStatus.archived).limit(5000)
            )
        ).all()
    )


def match_source(
    candidates: list[Source], title: str, author: str | None
) -> tuple[Source | None, str]:
    """The source of the library this book is: by title (ignoring case and accents),
    or the single source whose title contains it. Returns (source, how)."""
    key = _fold(title)
    if not key:
        return None, "none"
    exact = [s for s in candidates if _fold(s.title) == key]
    if len(exact) == 1:
        return exact[0], "title"
    pool = exact or [
        s for s in candidates if len(key) >= 8 and (key in _fold(s.title) or _fold(s.title) in key)
    ]
    if len(pool) == 1:
        return pool[0], "title" if exact else "partial"
    if len(pool) > 1 and author:
        wanted = _surnames(author)
        by_author = [s for s in pool if wanted & _surnames(s.authors_text)]
        if len(by_author) == 1:
            return by_author[0], "title+author"
    return None, "ambiguous" if pool else "none"


async def _create_book_source(db: AsyncSession, title: str, author: str | None) -> Source:
    """A book that is not in the library, so its highlights have somewhere to live.
    It has no file: its page shows the highlights and nothing is extracted from it."""
    from kos.library import sections

    source = Source(
        title=title[:500],
        kind=SourceKind.note,
        status=SourceStatus.ready,
        authors_text=author,
        notes="Libro sin archivo, creado al importar subrayados de un lector de libros"
        " electrónicos. Sube el archivo del libro para poder citar sus fragmentos.",
    )
    db.add(source)
    await db.flush()
    await sections.add(db, source.id, "libros", origin="auto")
    db.add(
        AuditLog(
            actor="user",
            action="source.added",
            subject_table="sources",
            subject_id=str(source.id),
            after={"title": source.title, "from": "highlight-import"},
        )
    )
    return source


# ---- the import ------------------------------------------------------------------------


@dataclass
class BookOutcome:
    title: str
    author: str | None
    highlights: int
    matched_by: str = "none"
    source_id: str | None = None
    source_title: str | None = None
    imported: int = 0
    already: int = 0
    created_source: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "author": self.author,
            "highlights": self.highlights,
            "matched_by": self.matched_by,
            "source_id": self.source_id,
            "source_title": self.source_title,
            "imported": self.imported,
            "already": self.already,
            "created_source": self.created_source,
        }


@dataclass
class _Book:
    title: str
    author: str | None
    clippings: list[Clipping] = field(default_factory=list)


def group_books(clippings: list[Clipping]) -> list[_Book]:
    books: dict[str, _Book] = {}
    for c in clippings:
        key = _fold(c.book_title)
        book = books.setdefault(key, _Book(c.book_title, c.book_author))
        if book.author is None and c.book_author:
            book.author = c.book_author
        book.clippings.append(c)
    return list(books.values())


async def _store_book(
    db: AsyncSession, source: Source, clippings: list[Clipping]
) -> tuple[int, int]:
    """Save a book's highlights on its source. Returns (imported, already there)."""
    existing = set(
        (
            await db.scalars(
                select(PdfAnnotation.external_key).where(
                    PdfAnnotation.source_id == source.id,
                    PdfAnnotation.external_key.is_not(None),
                )
            )
        ).all()
    )
    imported = already = 0
    for c in clippings:
        key = c.key
        if key in existing:
            already += 1
            continue
        existing.add(key)
        db.add(
            PdfAnnotation(
                source_id=source.id,
                version_id=None,
                ink_id=key[-80:],
                type="highlight",
                page=max((c.page or 1) - 1, 0),
                origin=c.origin,
                location=c.location,
                highlighted_at=c.highlighted_at,
                external_key=key,
                text=c.text,
                comment=c.note,
                data={
                    "id": key[-80:],
                    "type": "imported-highlight",
                    "page": max((c.page or 1) - 1, 0),
                    "origin": c.origin,
                    "location": c.location,
                    "book": c.book_title,
                },
            )
        )
        imported += 1
    return imported, already


async def run_import(
    db: AsyncSession,
    path: Path,
    filename: str | None,
    *,
    dry_run: bool = True,
    source_id: str | None = None,
    create_missing: bool = False,
) -> dict[str, Any]:
    data = await asyncio.to_thread(path.read_bytes)
    fmt, clippings = parse_file(data, filename)
    forced: Source | None = None
    if source_id:
        try:
            forced = await db.get(Source, uuid.UUID(source_id))
        except ValueError:
            raise HighlightImportError("fuente no válida") from None
        if forced is None:
            raise HighlightImportError("fuente no encontrada")
    books = group_books(clippings)
    candidates = [] if forced is not None else await load_sources(db)
    outcomes: list[BookOutcome] = []
    for book in books:
        outcome = BookOutcome(title=book.title, author=book.author, highlights=len(book.clippings))
        source = forced
        if source is not None:
            outcome.matched_by = "chosen"
        else:
            source, outcome.matched_by = match_source(candidates, book.title, book.author)
        if source is None and create_missing and not dry_run:
            source = await _create_book_source(db, book.title, book.author)
            outcome.created_source = True
            outcome.matched_by = "created"
        if source is not None:
            outcome.source_id, outcome.source_title = str(source.id), source.title
            if dry_run:
                outcome.already = await _already_count(db, source.id, book.clippings)
                outcome.imported = len(book.clippings) - outcome.already
            else:
                outcome.imported, outcome.already = await _store_book(db, source, book.clippings)
        outcomes.append(outcome)
    if not dry_run:
        db.add(
            AuditLog(
                actor="user",
                action="highlights.imported",
                subject_table="pdf_annotations",
                subject_id=None,
                after={
                    "format": fmt,
                    "books": len(outcomes),
                    "imported": sum(o.imported for o in outcomes),
                },
            )
        )
        await db.commit()
    return {
        "format": fmt,
        "dry_run": dry_run,
        "highlights": len(clippings),
        "books": len(outcomes),
        "matched_books": sum(1 for o in outcomes if o.source_id),
        "unmatched_books": sum(1 for o in outcomes if not o.source_id),
        "imported": sum(o.imported for o in outcomes),
        "already": sum(o.already for o in outcomes),
        "items": [o.as_dict() for o in outcomes],
    }


async def _already_count(db: AsyncSession, source_id: uuid.UUID, clippings: list[Clipping]) -> int:
    keys = [c.key for c in clippings]
    if not keys:
        return 0
    return (
        await db.scalar(
            select(func.count()).where(
                PdfAnnotation.source_id == source_id, PdfAnnotation.external_key.in_(keys)
            )
        )
        or 0
    )
