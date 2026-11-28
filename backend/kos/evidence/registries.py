"""Searching studies outside the library and bringing their record in.

Three registries, each for one job:

* **PubMed** (NCBI E-utilities): search biomedical and sports-science literature;
* **Semantic Scholar**: search any field, and it often knows the open-access PDF;
* **Unpaywall**: given a DOI, where a legal free copy of the article is.

What leaves the server: the words you type (to PubMed or Semantic Scholar) and a
DOI (to Unpaywall or Crossref). Nothing else; no identifier of yours, and the
contact address only if you set ``KOS_CROSSREF_MAILTO`` / ``KOS_UNPAYWALL_EMAIL``
yourself (the registries ask for one so they can warn about heavy use).

Every answer is **external data**: it is parsed into plain fields (tags stripped,
lengths capped), never run, never put in a prompt as instructions. Methodological
quality is never taken from a registry: only the user assesses it.
"""

import html
import re
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import quote

import httpx

from kos.config import get_settings
from kos.evidence.doi import USER_AGENT, InvalidDOI, normalize_doi

# Tests replace this with an httpx.MockTransport.
TRANSPORT: httpx.AsyncBaseTransport | None = None

SOURCES = ("pubmed", "semantic_scholar")
MAX_RESULTS = 25


class RegistryError(Exception):
    pass


class RegistryUnavailable(RegistryError):
    pass


class NotConfigured(RegistryError):
    pass


def _text(value: Any, limit: int) -> str | None:
    if isinstance(value, list):
        value = value[0] if value else None
    if not isinstance(value, str):
        return None
    value = html.unescape(re.sub(r"<[^>]+>", " ", value))
    value = re.sub(r"\s+", " ", value).strip()
    return value[:limit] or None


def _year(value: Any) -> int | None:
    if isinstance(value, int) and 1400 < value < 2200:
        return value
    m = re.search(r"\b(1[4-9]\d{2}|2[01]\d{2})\b", str(value or ""))
    return int(m.group(1)) if m else None


@dataclass
class Record:
    """A study as a registry describes it, in the app's own fields."""

    source: str  # pubmed | semantic_scholar
    external_id: str
    title: str
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    journal: str | None = None
    doi: str | None = None
    abstract: str | None = None
    url: str | None = None
    record_type: str | None = None
    # Open access, as the registry says (Unpaywall is asked separately by DOI).
    pdf_url: str | None = None
    citations: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    def publication_fields(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "year": self.year,
            "doi": self.doi,
            "journal": self.journal,
            "authors_text": "; ".join(self.authors)[:5000] or None,
            "abstract": self.abstract,
            "url": self.url,
            "record_type": self.record_type,
        }


def _client(base_url: str, timeout: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=base_url,
        timeout=timeout,
        headers={"User-Agent": USER_AGENT},
        transport=TRANSPORT,
        follow_redirects=True,
    )


async def _get(client: httpx.AsyncClient, path: str, params: dict[str, Any], who: str) -> Any:
    try:
        r = await client.get(path, params=params)
    except httpx.HTTPError as exc:
        raise RegistryUnavailable(f"{who} no responde: {type(exc).__name__}") from None
    if r.status_code == 404:
        return None
    if r.status_code == 429:
        raise RegistryUnavailable(f"{who} ha limitado las peticiones; prueba en un minuto")
    if r.status_code != 200:
        raise RegistryUnavailable(f"{who} respondió {r.status_code}")
    try:
        return r.json()
    except ValueError:
        raise RegistryUnavailable(f"respuesta de {who} no válida") from None


# ---- PubMed ----------------------------------------------------------------------------


def _pubmed_params(s) -> dict[str, Any]:
    from kos.app_settings import contact_now

    params: dict[str, Any] = {"db": "pubmed", "retmode": "json", "tool": "KnowledgeOS"}
    if s.pubmed_api_key:
        params["api_key"] = s.pubmed_api_key
    if contact := contact_now():  # NCBI asks for a contact for heavy use; only if you set one
        params["email"] = contact
    return params


def parse_pubmed_summary(uid: str, rec: dict[str, Any]) -> Record:
    ids = rec.get("articleids") or []
    doi = None
    for item in ids:
        if isinstance(item, dict) and str(item.get("idtype", "")).lower() == "doi":
            try:
                doi = normalize_doi(str(item.get("value", "")))
            except InvalidDOI:
                doi = None
            break
    authors = []
    for a in rec.get("authors") or []:
        if isinstance(a, dict) and (name := _text(a.get("name"), 300)):
            authors.append(name)
    kinds = [k for k in (rec.get("pubtype") or []) if isinstance(k, str)]
    return Record(
        source="pubmed",
        external_id=str(uid)[:40],
        title=_text(rec.get("title"), 2000) or "(sin título)",
        authors=authors[:50],
        year=_year(rec.get("pubdate") or rec.get("epubdate")),
        journal=_text(rec.get("fulljournalname") or rec.get("source"), 500),
        doi=doi,
        url=f"https://pubmed.ncbi.nlm.nih.gov/{quote(str(uid))}/",
        record_type=_text(kinds, 60),
    )


async def search_pubmed(query: str, limit: int) -> list[Record]:
    s = get_settings()
    async with _client(s.pubmed_base_url, s.registry_timeout_seconds) as client:
        data = await _get(
            client,
            "/esearch.fcgi",
            {**_pubmed_params(s), "term": query, "retmax": limit, "sort": "relevance"},
            "PubMed",
        )
        ids = ((data or {}).get("esearchresult") or {}).get("idlist") or []
        ids = [str(i) for i in ids if str(i).isdigit()][:limit]
        if not ids:
            return []
        summary = await _get(
            client, "/esummary.fcgi", {**_pubmed_params(s), "id": ",".join(ids)}, "PubMed"
        )
    result = (summary or {}).get("result") or {}
    out = []
    for uid in ids:
        rec = result.get(uid)
        if isinstance(rec, dict) and not rec.get("error"):
            out.append(parse_pubmed_summary(uid, rec))
    return out


async def fetch_pubmed(pmid: str) -> Record | None:
    """One PubMed record, with its abstract (esummary does not carry it)."""
    if not pmid.isdigit():
        raise RegistryError("identificador de PubMed no válido")
    s = get_settings()
    async with _client(s.pubmed_base_url, s.registry_timeout_seconds) as client:
        summary = await _get(client, "/esummary.fcgi", {**_pubmed_params(s), "id": pmid}, "PubMed")
        rec = ((summary or {}).get("result") or {}).get(pmid)
        if not isinstance(rec, dict) or rec.get("error"):
            return None
        record = parse_pubmed_summary(pmid, rec)
        try:
            r = await client.get(
                "/efetch.fcgi",
                params={**_pubmed_params(s), "retmode": "text", "rettype": "abstract", "id": pmid},
            )
            if r.status_code == 200:
                record.abstract = _text(r.text, 10_000)
        except httpx.HTTPError:
            pass
    return record


# ---- Semantic Scholar ------------------------------------------------------------------

S2_FIELDS = (
    "title,abstract,year,venue,externalIds,authors.name,openAccessPdf,publicationTypes,"
    "citationCount,url"
)


def parse_s2(rec: dict[str, Any]) -> Record | None:
    if not isinstance(rec, dict):
        return None
    ids = rec.get("externalIds") or {}
    doi = None
    if isinstance(ids, dict) and ids.get("DOI"):
        try:
            doi = normalize_doi(str(ids["DOI"]))
        except InvalidDOI:
            doi = None
    authors = [
        name
        for a in (rec.get("authors") or [])
        if isinstance(a, dict) and (name := _text(a.get("name"), 300))
    ]
    pdf = rec.get("openAccessPdf")
    pdf_url = _text((pdf or {}).get("url"), 1000) if isinstance(pdf, dict) else None
    paper_id = _text(rec.get("paperId"), 60)
    if not paper_id:
        return None
    kinds = [k for k in (rec.get("publicationTypes") or []) if isinstance(k, str)]
    return Record(
        source="semantic_scholar",
        external_id=paper_id,
        title=_text(rec.get("title"), 2000) or "(sin título)",
        authors=authors[:50],
        year=_year(rec.get("year")),
        journal=_text(rec.get("venue"), 500),
        doi=doi,
        abstract=_text(rec.get("abstract"), 10_000),
        url=_text(rec.get("url"), 500)
        or (f"https://www.semanticscholar.org/paper/{quote(paper_id)}"),
        record_type=_text(kinds, 60),
        pdf_url=pdf_url if (pdf_url or "").startswith(("https://", "http://")) else None,
        citations=rec.get("citationCount") if isinstance(rec.get("citationCount"), int) else None,
    )


def _s2_headers(s) -> dict[str, str]:
    return {"x-api-key": s.semantic_scholar_api_key} if s.semantic_scholar_api_key else {}


async def search_semantic_scholar(query: str, limit: int) -> list[Record]:
    s = get_settings()
    async with _client(s.semantic_scholar_base_url, s.registry_timeout_seconds) as client:
        client.headers.update(_s2_headers(s))
        data = await _get(
            client,
            "/graph/v1/paper/search",
            {"query": query, "limit": limit, "fields": S2_FIELDS},
            "Semantic Scholar",
        )
    items = (data or {}).get("data") or []
    return [r for r in (parse_s2(i) for i in items) if r is not None]


async def fetch_semantic_scholar(paper_id: str) -> Record | None:
    """One paper by its Semantic Scholar id, or by «DOI:10.x/y»."""
    # «..» would walk out of the paper path, and a leading «/» would change it
    shape = r"[A-Za-z0-9:._\-]{4,100}(/[A-Za-z0-9:._\-]{1,100})?"
    if ".." in paper_id or not re.fullmatch(shape, paper_id):
        raise RegistryError("identificador de Semantic Scholar no válido")
    s = get_settings()
    async with _client(s.semantic_scholar_base_url, s.registry_timeout_seconds) as client:
        client.headers.update(_s2_headers(s))
        data = await _get(
            client,
            f"/graph/v1/paper/{quote(paper_id, safe=':./')}",
            {"fields": S2_FIELDS},
            "Semantic Scholar",
        )
    return parse_s2(data) if data else None


async def search(query: str, source: str = "pubmed", limit: int = 10) -> list[Record]:
    query = " ".join((query or "").split())[:300]
    if len(query) < 3:
        raise RegistryError("escribe al menos 3 caracteres")
    limit = max(1, min(limit, MAX_RESULTS))
    if source == "pubmed":
        return await search_pubmed(query, limit)
    if source == "semantic_scholar":
        return await search_semantic_scholar(query, limit)
    raise RegistryError("buscador no válido")


async def fetch(source: str, external_id: str) -> Record | None:
    if source == "pubmed":
        return await fetch_pubmed(external_id)
    if source == "semantic_scholar":
        return await fetch_semantic_scholar(external_id)
    raise RegistryError("buscador no válido")


# ---- Unpaywall: where a free legal copy is ---------------------------------------------


@dataclass
class OpenAccess:
    doi: str
    is_oa: bool
    pdf_url: str | None = None
    landing_url: str | None = None
    license: str | None = None
    version: str | None = None  # publishedVersion | acceptedVersion | submittedVersion
    host: str | None = None  # publisher | repository
    journal_is_oa: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_unpaywall(data: dict[str, Any]) -> OpenAccess:
    best = data.get("best_oa_location") or {}
    if not isinstance(best, dict):
        best = {}
    pdf = _text(best.get("url_for_pdf"), 1000)
    return OpenAccess(
        doi=normalize_doi(str(data.get("doi", ""))),
        is_oa=bool(data.get("is_oa")),
        pdf_url=pdf if (pdf or "").startswith(("https://", "http://")) else None,
        landing_url=_text(best.get("url_for_landing_page") or best.get("url"), 1000),
        license=_text(best.get("license"), 100),
        version=_text(best.get("version"), 40),
        host=_text(best.get("host_type"), 40),
        journal_is_oa=bool(data.get("journal_is_oa")),
    )


async def open_access(doi: str) -> OpenAccess:
    """Ask Unpaywall for a free legal copy of a DOI. Only the DOI and the contact
    address you configured are sent."""
    from kos.app_settings import contact_now

    s = get_settings()
    contact = contact_now()
    if not contact:
        raise NotConfigured(
            "Unpaywall necesita una dirección de contacto para responder: ponla en la"
            " página IA, en «Buscadores de estudios» (o en el .env del servidor,"
            " KOS_CROSSREF_MAILTO)"
        )
    doi = normalize_doi(doi)
    async with _client(s.unpaywall_base_url, s.registry_timeout_seconds) as client:
        data = await _get(client, f"/v2/{quote(doi, safe='/')}", {"email": contact}, "Unpaywall")
    if not data or not isinstance(data, dict) or not data.get("doi"):
        raise RegistryError("Unpaywall no conoce ese DOI")
    return parse_unpaywall(data)


# ---- finding the DOI of a work we only know by author, year and title ------------------


def _fold(value: str) -> str:
    import unicodedata

    value = unicodedata.normalize("NFKD", (value or "").lower())
    value = "".join(c for c in value if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def title_similarity(a: str, b: str) -> float:
    """Share of the words of the shorter title that the other one also has."""
    wa, wb = set(_fold(a).split()), set(_fold(b).split())
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / min(len(wa), len(wb))


@dataclass
class DoiGuess:
    doi: str
    title: str
    year: int | None
    similarity: float
    authors_text: str | None = None


async def find_doi(
    title: str, first_author: str | None = None, year: int | None = None
) -> DoiGuess | None:
    """Ask Crossref for the DOI of a work. A candidate counts only when its title
    matches well (≥ 0.85 of the words) and the year is the same or next (papers get
    an online date and a print date). Returns None when nothing is sure enough."""
    from kos.evidence.doi import parse_work

    title = " ".join((title or "").split())[:300]
    if len(_fold(title).split()) < 3:
        return None
    s = get_settings()
    params: dict[str, Any] = {
        "query.bibliographic": " ".join(x for x in (title, first_author or "") if x)[:400],
        "rows": 5,
        "select": "DOI,title,author,issued,container-title,type",
    }
    if year:
        params["filter"] = f"from-pub-date:{year - 1}-01-01,until-pub-date:{year + 1}-12-31"
    from kos.app_settings import contact_now

    if contact := contact_now():
        params["mailto"] = contact
    async with _client(s.crossref_base_url, s.crossref_timeout_seconds) as client:
        data = await _get(client, "/works", params, "Crossref")
    items = ((data or {}).get("message") or {}).get("items") or []
    best: DoiGuess | None = None
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            work = parse_work(item)
        except Exception:  # noqa: BLE001,S112 - a record we cannot read is just skipped
            continue
        score = title_similarity(title, work.title)
        if score < 0.85:
            continue
        if year and work.year and abs(work.year - year) > 1:
            continue
        if best is None or score > best.similarity:
            best = DoiGuess(
                doi=work.doi,
                title=work.title,
                year=work.year,
                similarity=round(score, 3),
                authors_text=work.authors_text,
            )
    return best
