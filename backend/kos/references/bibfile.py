"""Reading bibliography files: BibTeX (``.bib``) and RIS (``.ris``).

Both are plain text written by reference managers (Zotero, Mendeley, EndNote…).
The content is **external data**: it is parsed into plain fields only (lengths
capped, no field ever becomes an instruction) and it never reaches a prompt.

What is taken from each record: type, title, authors, year, DOI, journal,
publisher, abstract, URL, keywords, the citation key and the paths of the
attached files (Zotero writes them in ``file``/``L1`` when the export includes
them). Everything else is ignored on purpose: the study sheet only has these
fields, and the methodological assessment is always the user's.
"""

import re
from dataclasses import dataclass, field

MAX_ENTRIES = 5000
MAX_FIELD = 20_000
MAX_AUTHORS = 50
MAX_FILES = 10
MAX_TEXT_BYTES = 32 * 1024 * 1024


class BibParseError(Exception):
    pass


@dataclass
class BibEntry:
    """One record of a bibliography file, in the app's own terms."""

    title: str
    entry_type: str = "other"  # article | book | chapter | thesis | conference | report | other
    raw_type: str = ""  # as written in the file (journalArticle, JOUR…)
    cite_key: str | None = None
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    doi: str | None = None
    journal: str | None = None
    publisher: str | None = None
    abstract: str | None = None
    url: str | None = None
    keywords: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)  # paths inside the export


# ---- shared cleaning ------------------------------------------------------------------

_DOI_IN_TEXT = re.compile(r"10\.\d{4,9}/[^\s,;}\"'<>]+")
_YEAR = re.compile(r"(1[5-9]\d{2}|20\d{2}|21\d{2})")


def _clean(value: str, limit: int = MAX_FIELD) -> str:
    """Collapse whitespace and drop control characters."""
    value = "".join(c for c in value if c >= " " or c in "\t\n")
    return re.sub(r"\s+", " ", value).strip()[:limit]


def _year_of(value: str) -> int | None:
    m = _YEAR.search(value)
    return int(m.group(1)) if m else None


def _doi_of(value: str) -> str | None:
    m = _DOI_IN_TEXT.search(value.replace("\\", ""))
    if not m:
        return None
    doi = m.group(0).rstrip(".,;)]>").lower()
    return doi[:200] if len(doi) > 7 else None


def _split_authors(value: str, separator: str) -> list[str]:
    out: list[str] = []
    for raw in value.split(separator):
        name = _clean(raw, 300).strip(" ,;")
        # «Smith, John» stays as written: that is how the Autores library shows them.
        if name and name.lower() not in ("et al.", "et al", "others") and name not in out:
            out.append(name)
    return out[:MAX_AUTHORS]


def _keywords(value: str) -> list[str]:
    parts = re.split(r"[,;]", value)
    return [k for k in (_clean(p, 100) for p in parts) if k][:30]


# ---- BibTeX ---------------------------------------------------------------------------

# LaTeX accents: \'e, \'{e}, {\'e}, \"a, \~n, \c{c}, \ss …
_ACCENTS = {
    "'": {"a": "á", "e": "é", "i": "í", "o": "ó", "u": "ú", "y": "ý", "n": "ń", "c": "ć"},
    "`": {"a": "à", "e": "è", "i": "ì", "o": "ò", "u": "ù"},
    '"': {"a": "ä", "e": "ë", "i": "ï", "o": "ö", "u": "ü", "y": "ÿ"},
    "^": {"a": "â", "e": "ê", "i": "î", "o": "ô", "u": "û"},
    "~": {"a": "ã", "n": "ñ", "o": "õ"},
    "c": {"c": "ç", "s": "ş"},
    "v": {"c": "č", "s": "š", "z": "ž", "r": "ř"},
    "=": {"a": "ā", "e": "ē", "i": "ī", "o": "ō", "u": "ū"},
    ".": {"z": "ż", "c": "ċ"},
    "u": {"a": "ă", "g": "ğ"},
    "H": {"o": "ő", "u": "ű"},
    "k": {"a": "ą", "e": "ę"},
}
_SPECIAL = {
    r"\ss": "ß",
    r"\ae": "æ",
    r"\AE": "Æ",
    r"\oe": "œ",
    r"\OE": "Œ",
    r"\o": "ø",
    r"\O": "Ø",
    r"\l": "ł",
    r"\L": "Ł",
    r"\aa": "å",
    r"\AA": "Å",
    r"\&": "&",
    r"\%": "%",
    r"\_": "_",
    r"\#": "#",
    r"\$": "$",
    r"\textendash": "–",
    r"\textemdash": "—",
    r"--": "–",
}
_ACCENT_RE = re.compile(r"\\([`'\"^~=.cvuHk])\s*\{?([A-Za-z])\}?")


def delatex(value: str) -> str:
    """Plain text from a BibTeX value: accents decoded, grouping braces removed."""
    value = _ACCENT_RE.sub(
        lambda m: (
            _ACCENTS.get(m.group(1), {}).get(m.group(2).lower(), m.group(2))
            if m.group(2).islower()
            else _ACCENTS.get(m.group(1), {}).get(m.group(2).lower(), m.group(2)).upper()
        ),
        value,
    )
    for src, dst in _SPECIAL.items():
        value = value.replace(src, dst)
    # dotless i and j («Gorost{\\i}aga»): the letter itself
    value = re.sub(r"\\([ij])(?![a-zA-Z])", r"\1", value)
    value = re.sub(r"\\[a-zA-Z]+\s*", " ", value)  # any other command: dropped
    return value.replace("{", "").replace("}", "").replace("\\", "")


BIBTEX_TYPES = {
    "article": "article",
    "inproceedings": "conference",
    "conference": "conference",
    "book": "book",
    "booklet": "book",
    "inbook": "chapter",
    "incollection": "chapter",
    "phdthesis": "thesis",
    "mastersthesis": "thesis",
    "thesis": "thesis",
    "techreport": "report",
    "report": "report",
    "online": "webpage",
    "electronic": "webpage",
    "misc": "other",
    "unpublished": "other",
}
# Entry types that are not records (@string, @preamble, @comment).
_SKIP_TYPES = {"string", "preamble", "comment"}


def _bib_value(text: str, i: int) -> tuple[str, int]:
    """Read one value starting at ``i``: {braced}, "quoted", a number or a bare word.
    Returns the raw value and the position after it."""
    n = len(text)
    while i < n and text[i].isspace():
        i += 1
    if i >= n:
        return "", i
    if text[i] == "{":
        depth, start = 0, i
        while i < n:
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    return text[start + 1 : i], i + 1
            elif text[i] == "\\":
                i += 1
            i += 1
        return text[start + 1 :], n
    if text[i] == '"':
        start, depth = i + 1, 0
        i += 1
        while i < n:
            if text[i] == "\\":
                i += 1
            elif text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth = max(depth - 1, 0)
            elif text[i] == '"' and depth == 0:
                return text[start:i], i + 1
            i += 1
        return text[start:], n
    m = re.compile(r"[^,}\s]+").match(text, i)
    return (m.group(0), m.end()) if m else ("", i + 1)


def _bib_fields(body: str) -> tuple[str | None, dict[str, str]]:
    """Citation key and fields of one entry body (what is inside ``@type{ … }``)."""
    fields: dict[str, str] = {}
    i, n = 0, len(body)
    cite_key = None
    first = True
    while i < n:
        while i < n and (body[i].isspace() or body[i] == ","):
            i += 1
        m = re.compile(r"([A-Za-z][\w:.+-]*)\s*=").match(body, i)
        if m is None:
            m2 = re.compile(r"[^,\s]+").match(body, i)
            if m2 is None:
                break
            if first:
                cite_key = m2.group(0)[:300]
            i = m2.end()
            first = False
            continue
        first = False
        name = m.group(1).lower()
        value, i = _bib_value(body, m.end())
        parts = [value]
        # concatenation: title = "a" # "b" (@string names resolve to themselves)
        while i < n:
            j = i
            while j < n and body[j].isspace():
                j += 1
            if j >= n or body[j] != "#":
                break
            extra, i = _bib_value(body, j + 1)
            parts.append(extra)
        if name not in fields:
            fields[name] = " ".join(p for p in parts if p)[: MAX_FIELD * 2]
    return cite_key, fields


def _zotero_files(value: str) -> list[str]:
    """Paths in a BibTeX ``file`` field. Zotero writes
    ``Description:relative/path.pdf:application/pdf``, several separated by ``;``."""
    out: list[str] = []
    for item in re.split(r"[;\n]", value):
        item = item.strip()
        if not item:
            continue
        # Escaped colons inside the path (Zotero uses \: ) are restored.
        parts = [p.replace("\\:", ":") for p in re.split(r"(?<!\\):", item)]
        candidates = [p for p in parts if "/" in p or "\\" in p or "." in p]
        path = next((p for p in candidates if re.search(r"\.[A-Za-z0-9]{2,5}$", p.strip())), None)
        if path:
            out.append(path.strip()[:1000])
    return out[:MAX_FILES]


def parse_bibtex(text: str) -> list[BibEntry]:
    entries: list[BibEntry] = []
    for m in re.finditer(r"@([A-Za-z]+)\s*[{(]", text):
        kind = m.group(1).lower()
        body, _ = _bib_value(text, m.end() - 1)
        if kind in _SKIP_TYPES:
            continue
        cite_key, fields = _bib_fields(body)
        entry = _entry_from_bibtex(kind, cite_key, fields)
        if entry is not None:
            entries.append(entry)
        if len(entries) >= MAX_ENTRIES:
            break
    return entries


def _entry_from_bibtex(kind: str, cite_key: str | None, fields: dict[str, str]) -> BibEntry | None:
    def get(*names: str) -> str:
        for name in names:
            if fields.get(name):
                return delatex(fields[name])
        return ""

    title = _clean(get("title", "booktitle"), 2000)
    authors = _split_authors(get("author"), " and ")
    if not title:
        title = (
            f"{authors[0]} ({_year_of(get('year', 'date')) or '?'})"
            if authors
            else _clean(cite_key or "", 200)
        )
    if not title:
        return None
    return BibEntry(
        title=title,
        entry_type=BIBTEX_TYPES.get(kind, "other"),
        raw_type=kind[:60],
        cite_key=_clean(cite_key or "", 300) or None,
        authors=authors or _split_authors(get("editor"), " and "),
        year=_year_of(get("year", "date", "issued")),
        doi=_doi_of(get("doi")) or _doi_of(get("url")),
        journal=_clean(get("journal", "journaltitle", "booktitle", "series"), 500) or None,
        publisher=_clean(get("publisher", "institution", "school"), 500) or None,
        abstract=_clean(get("abstract"), 10_000) or None,
        url=_url(get("url", "howpublished")),
        keywords=_keywords(get("keywords")),
        files=_zotero_files(fields.get("file") or fields.get("pdf") or ""),
    )


def _url(value: str) -> str | None:
    value = value.strip()
    m = re.search(r"https?://[^\s{}\\]+", value)
    return m.group(0)[:500] if m else None


# ---- RIS ------------------------------------------------------------------------------

RIS_TYPES = {
    "JOUR": "article",
    "EJOUR": "article",
    "BOOK": "book",
    "EBOOK": "book",
    "CHAP": "chapter",
    "ECHAP": "chapter",
    "CONF": "conference",
    "CPAPER": "conference",
    "THES": "thesis",
    "RPRT": "report",
    "ELEC": "webpage",
    "WEB": "webpage",
}
_RIS_LINE = re.compile(r"^([A-Z][A-Z0-9])  - ?(.*)$")


def parse_ris(text: str) -> list[BibEntry]:
    entries: list[BibEntry] = []
    current: dict[str, list[str]] = {}
    last: str | None = None

    def finish() -> None:
        nonlocal current, last
        if current:
            entry = _entry_from_ris(current)
            if entry is not None:
                entries.append(entry)
        current, last = {}, None

    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        m = _RIS_LINE.match(line)
        if m is None:
            if last and line.strip() and current.get(last):
                current[last][-1] = (current[last][-1] + " " + line.strip())[: MAX_FIELD * 2]
            continue
        tag, value = m.group(1), m.group(2).strip()
        if tag == "ER":
            finish()
            if len(entries) >= MAX_ENTRIES:
                break
            continue
        if tag == "TY" and current:  # a file without ER between records
            finish()
        current.setdefault(tag, []).append(value[: MAX_FIELD * 2])
        last = tag
    finish()
    return entries[:MAX_ENTRIES]


def _entry_from_ris(rec: dict[str, list[str]]) -> BibEntry | None:
    def first(*tags: str) -> str:
        for tag in tags:
            for value in rec.get(tag, []):
                if value.strip():
                    return value
        return ""

    authors = _split_authors("; ".join(rec.get("AU", []) + rec.get("A1", [])), ";")
    title = _clean(first("TI", "T1", "BT", "CT"), 2000)
    year = _year_of(first("PY", "Y1", "DA"))
    if not title:
        title = f"{authors[0]} ({year or '?'})" if authors else ""
    if not title:
        return None
    raw_type = first("TY").strip().upper()[:60]
    files = [
        p for p in (_clean(v, 1000) for v in rec.get("L1", []) + rec.get("L2", [])) if p
    ] or _zotero_files(first("file"))
    return BibEntry(
        title=title,
        entry_type=RIS_TYPES.get(raw_type, "other"),
        raw_type=raw_type,
        cite_key=_clean(first("ID"), 300) or None,
        authors=authors or _split_authors("; ".join(rec.get("ED", [])), ";"),
        year=year,
        doi=_doi_of(first("DO", "DI")) or _doi_of(first("UR", "L3")),
        journal=_clean(first("JO", "JF", "T2", "JA", "SO"), 500) or None,
        publisher=_clean(first("PB"), 500) or None,
        abstract=_clean(first("AB", "N2"), 10_000) or None,
        url=_url(first("UR", "L3")),
        keywords=[k for v in rec.get("KW", []) for k in _keywords(v)][:30],
        files=[f for f in files if not f.lower().startswith("http")][:MAX_FILES],
    )


# ---- entry point ----------------------------------------------------------------------


def decode(data: bytes) -> str:
    """Bibliography files come in UTF-8 (with or without BOM) or Latin-1."""
    if len(data) > MAX_TEXT_BYTES:
        raise BibParseError("el archivo de bibliografía es demasiado grande")
    for encoding in ("utf-8-sig", "utf-16", "latin-1"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, UnicodeError):
            continue
    raise BibParseError("no se pudo leer el archivo (¿no es texto?)")


def sniff(text: str) -> str:
    """ "bibtex" or "ris" from the content, not the extension."""
    if _RIS_LINE.match(text.lstrip().split("\n", 1)[0] if text.strip() else ""):
        return "ris"
    if re.search(r"^\s*TY {2}- ", text, re.M):
        return "ris"
    if re.search(r"@[A-Za-z]+\s*[{(]", text):
        return "bibtex"
    raise BibParseError("el archivo no parece BibTeX ni RIS")


def parse(data: bytes, filename: str | None = None) -> tuple[str, list[BibEntry]]:
    """(format, entries) of a bibliography file. The extension only breaks ties."""
    text = decode(data)
    try:
        fmt = sniff(text)
    except BibParseError:
        ext = (filename or "").lower().rsplit(".", 1)[-1]
        if ext not in ("bib", "bibtex", "ris", "txt"):
            raise
        fmt = "ris" if ext == "ris" else "bibtex"
    entries = parse_bibtex(text) if fmt == "bibtex" else parse_ris(text)
    if not entries:
        raise BibParseError("el archivo no contiene ninguna referencia que se pueda leer")
    return fmt, entries
