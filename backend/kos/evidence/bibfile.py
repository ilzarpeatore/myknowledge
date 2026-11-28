"""Read bibliography exports (Zotero, Mendeley, EndNote...): BibTeX (.bib) and RIS
(.ris). Only what a study's sheet needs: title, authors, year, DOI, journal, abstract,
URL and the record type. Text in the file is data; nothing in it is executed."""

import re
from typing import Any

MAX_ENTRIES = 5000

RIS_TYPES = {
    "JOUR": "journal-article",
    "BOOK": "book",
    "CHAP": "book-chapter",
    "CONF": "proceedings-article",
    "THES": "thesis",
    "RPRT": "report",
}
BIB_TYPES = {
    "article": "journal-article",
    "book": "book",
    "incollection": "book-chapter",
    "inproceedings": "proceedings-article",
    "phdthesis": "thesis",
    "mastersthesis": "thesis",
    "techreport": "report",
}


def _clean(s: str) -> str:
    s = re.sub(r"\\[a-zA-Z]+\s*", "", s)  # LaTeX commands (\emph, \textit...)
    s = s.replace("{", "").replace("}", "").replace("\\&", "&").replace("~", " ")
    return " ".join(s.split()).strip()


def _year(v: str | None) -> int | None:
    m = re.search(r"(1[5-9]\d\d|20\d\d)", v or "")
    return int(m.group(1)) if m else None


def _entry(title, authors, year, doi, journal, abstract, url, rtype) -> dict[str, Any] | None:
    title = _clean(title or "")
    if not title:
        return None
    return {
        "title": title[:1000],
        "authors_text": "; ".join(a for a in (_clean(x) for x in authors) if a)[:5000] or None,
        "year": _year(year),
        "doi": (_clean(doi or "") or None),
        "journal": (_clean(journal or "") or None),
        "abstract": (_clean(abstract or "")[:20000] or None),
        "url": (url or "").strip() or None,
        "record_type": rtype,
    }


def parse_ris(text: str) -> list[dict[str, Any]]:
    out, cur = [], None
    for line in text.splitlines():
        m = re.match(r"^([A-Z][A-Z0-9])  - ?(.*)$", line.rstrip())
        if not m:
            continue
        tag, val = m.group(1), m.group(2).strip()
        if tag == "TY":
            cur = {"type": val, "AU": []}
        elif cur is None:
            continue
        elif tag == "ER":
            e = _entry(
                cur.get("TI") or cur.get("T1"),
                cur["AU"],
                cur.get("PY") or cur.get("Y1") or cur.get("DA"),
                cur.get("DO"),
                cur.get("JO") or cur.get("T2") or cur.get("JF"),
                cur.get("AB") or cur.get("N2"),
                cur.get("UR"),
                RIS_TYPES.get(cur["type"]),
            )
            if e:
                out.append(e)
            cur = None
        elif tag in ("AU", "A1"):
            cur["AU"].append(val)
        else:
            cur.setdefault(tag, val)
        if len(out) >= MAX_ENTRIES:
            break
    return out


def _bib_fields(body: str) -> dict[str, str]:
    """field = {value} | "value" | number, with nested braces."""
    fields, i, n = {}, 0, len(body)
    while i < n:
        m = re.compile(r"\s*,?\s*([A-Za-z][\w-]*)\s*=\s*").match(body, i)
        if not m:
            break
        key, i = m.group(1).lower(), m.end()
        if i < n and body[i] == "{":
            depth, j = 0, i
            while j < n:
                depth += body[j] == "{"
                depth -= body[j] == "}"
                if depth == 0:
                    break
                j += 1
            fields[key], i = body[i + 1 : j], j + 1
        elif i < n and body[i] == '"':
            j = body.find('"', i + 1)
            j = n if j < 0 else j
            fields[key], i = body[i + 1 : j], j + 1
        else:
            m2 = re.compile(r"[^,}]+").match(body, i)
            fields[key], i = (m2.group(0).strip(), m2.end()) if m2 else ("", i + 1)
    return fields


def parse_bibtex(text: str) -> list[dict[str, Any]]:
    out = []
    for m in re.finditer(r"@(\w+)\s*\{", text):
        kind = m.group(1).lower()
        if kind in ("comment", "string", "preamble"):
            continue
        depth, j = 1, m.end()
        while j < len(text) and depth:
            depth += text[j] == "{"
            depth -= text[j] == "}"
            j += 1
        body = text[m.end() : j - 1]
        body = body.split(",", 1)[1] if "," in body else ""  # drop the citation key
        f = _bib_fields(body)
        authors = re.split(r"\s+and\s+", f.get("author", "")) if f.get("author") else []
        e = _entry(
            f.get("title"),
            authors,
            f.get("year") or f.get("date"),
            f.get("doi"),
            f.get("journal") or f.get("journaltitle") or f.get("booktitle"),
            f.get("abstract"),
            f.get("url"),
            BIB_TYPES.get(kind),
        )
        if e:
            out.append(e)
        if len(out) >= MAX_ENTRIES:
            break
    return out


def parse(name: str, text: str) -> list[dict[str, Any]]:
    if name.lower().endswith(".ris") or re.search(r"^TY  - ", text, re.M):
        return parse_ris(text)
    return parse_bibtex(text)
