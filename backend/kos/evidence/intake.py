"""Bringing a study found in a registry into the library.

Two steps, both the user's decision:

* **the record**: it becomes a study in Estudios (reusing the one with the same DOI,
  or the same title and year), its authors become people of the Autores library, and
  the references already found in your documents that are that work get linked;
* **the PDF**, only when the article is open access: the file is downloaded and added
  to the Biblioteca linked to its study, so its fragments can be cited.

The download address comes from an external service, so it is checked before anything
is fetched: only http(s), never an address inside the server's own network, at most
three redirects (each one checked again), a size cap, and the file must really be a
PDF. Nothing is ever executed.
"""

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from kos.config import get_settings
from kos.evidence import service as ev
from kos.evidence.doi import USER_AGENT
from kos.evidence.registries import Record, RegistryError
from kos.library import authors as auth
from kos.library import service as library
from kos.library.blobstore import LocalBlobStore, TooLarge
from kos.models import AuditLog, Publication, Source
from kos.references.bibfile import BibEntry
from kos.references.bibimport import (
    existing_publication,
    link_references,
    set_publication_authors,
)

MAX_REDIRECTS = 3
DOWNLOAD_CHUNK = 256 * 1024
# Tests replace this with an httpx.MockTransport.
TRANSPORT: httpx.AsyncBaseTransport | None = None


class DownloadError(Exception):
    pass


def _entry_of(record: Record) -> BibEntry:
    return BibEntry(
        title=record.title,
        entry_type="article",
        raw_type=record.record_type or "",
        authors=list(record.authors),
        year=record.year,
        doi=record.doi,
        journal=record.journal,
        abstract=record.abstract,
        url=record.url,
    )


@dataclass
class Imported:
    publication: Publication
    created: bool
    new_authors: list[str]
    linked_references: int


async def import_record(db, record: Record) -> Imported:
    """The registry's record as a study of Estudios, with its authors and references."""
    entry = _entry_of(record)
    pub = await existing_publication(db, entry)
    created = pub is None
    fields = record.publication_fields()
    if pub is None:
        try:
            pub = await ev.create(
                db, fields, metadata_source={"semantic_scholar": "s2"}.get(record.source, "pubmed")
            )
        except ev.DuplicateDOI as exc:
            pub, created = exc.existing, False
        except ev.EvidenceError as exc:
            raise RegistryError(str(exc)) from None
    else:
        empty = {
            k: v for k, v in fields.items() if v and not getattr(pub, k, None) and k != "title"
        }
        if empty:
            await ev.update_fields(db, pub, empty)
    _ids, new_authors = await set_publication_authors(db, pub, record.authors)
    linked = await link_references(db, entry, pub)
    db.add(
        AuditLog(
            actor="user",
            action="publication.imported",
            subject_table="publications",
            subject_id=str(pub.id),
            after={
                "registry": record.source,
                "external_id": record.external_id,
                "created": created,
                "references_linked": linked,
            },
        )
    )
    await db.commit()
    return Imported(pub, created, new_authors, linked)


# ---- downloading the open-access copy --------------------------------------------------


def _internal_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return True
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def _through_proxy(url: str) -> bool:
    """httpx sends it through a proxy from the environment: then the connection is to
    the proxy (which resolves the name itself), not to the site."""
    proxies = {k for k, v in httpx._utils.get_environment_proxies().items() if v}
    return bool(proxies & {"all://", "https://", "http://"})


def connected_to_internal(response: httpx.Response, url: str) -> bool:
    """The address the connection really went to is internal. Resolving the name
    before connecting is not enough: a hostile DNS can answer differently the second
    time (DNS rebinding), so the peer of the open connection is checked too."""
    stream = response.extensions.get("network_stream")
    if stream is None or _through_proxy(url):
        return False  # a test transport, or a proxy that resolves it
    peer = stream.get_extra_info("server_addr")
    return bool(peer) and _internal_ip(str(peer[0]))


def _private(host: str) -> bool:
    """True when the name points (also) at an address inside the server's network."""
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except OSError:
        return True  # cannot be resolved: do not try to fetch it
    return any(_internal_ip(str(info[4][0])) for info in infos)


async def check_url(url: str) -> str:
    """The address to fetch, refused unless it is a public http(s) one."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise DownloadError("la dirección del PDF no es válida")
    if len(url) > 2000:
        raise DownloadError("la dirección del PDF es demasiado larga")
    if await asyncio.to_thread(_private, parts.hostname):
        raise DownloadError("la dirección del PDF apunta a la red interna del servidor")
    return url


async def fetch_pdf(
    store: LocalBlobStore, url: str, max_bytes: int, *, filename_hint: str = "estudio.pdf"
):
    """Download a PDF to the library's storage, checking every hop and the content."""
    settings = get_settings()
    seen = 0
    target = await check_url(url)
    async with httpx.AsyncClient(
        timeout=settings.registry_timeout_seconds,
        headers={"User-Agent": USER_AGENT, "Accept": "application/pdf,*/*"},
        transport=TRANSPORT,
        follow_redirects=False,
    ) as client:
        while True:
            try:
                response = await client.send(client.build_request("GET", target), stream=True)
            except httpx.HTTPError as exc:
                raise DownloadError(f"no se pudo descargar el PDF ({type(exc).__name__})") from None
            if connected_to_internal(response, target):
                await response.aclose()
                raise DownloadError("la dirección del PDF apunta a la red interna del servidor")
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("location", "")
                await response.aclose()
                seen += 1
                if seen > MAX_REDIRECTS or not location:
                    raise DownloadError("demasiadas redirecciones al descargar el PDF")
                target = await check_url(str(httpx.URL(target).join(location)))
                continue
            if response.status_code != 200:
                await response.aclose()
                raise DownloadError(f"el servidor del PDF respondió {response.status_code}")
            kind = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
            length = response.headers.get("content-length")
            if length and length.isdigit() and int(length) > max_bytes:
                await response.aclose()
                raise DownloadError("el PDF supera el tamaño máximo")
            try:
                staged = await store.stage(response.aiter_bytes(DOWNLOAD_CHUNK), max_bytes)
            except TooLarge:
                await response.aclose()
                raise DownloadError("el PDF supera el tamaño máximo") from None
            except Exception:
                await response.aclose()
                raise
            await response.aclose()
            break
    if not staged.head.startswith(b"%PDF-"):
        staged.discard()
        raise DownloadError(
            f"lo descargado no es un PDF ({kind or 'tipo desconocido'});"
            " ábrelo en el navegador y súbelo a mano si lo es"
        )
    return staged


async def attach_open_access(
    db, store: LocalBlobStore, pub: Publication, url: str, *, section: str = "estudios"
) -> dict[str, Any]:
    """Download the free copy of a study and add it to the library, linked to it."""
    settings = get_settings()
    max_bytes = min(settings.oa_download_max_mb, settings.max_upload_mb) * 1024 * 1024
    staged = await fetch_pdf(store, url, max_bytes)
    name = f"{(pub.title or 'estudio')[:120]}.pdf".replace("/", "-")
    try:
        result = await library.add_upload(db, store, staged, name, pub.title, section)
    except library.UnsupportedFile as exc:
        raise DownloadError(str(exc)) from None
    source: Source = result.source
    if source.publication_id is None:
        await ev.link_source(db, source, pub.id)
    from kos.references.bibimport import study_authors

    people = await study_authors(db, pub.id)
    if people and not source.author_rows:
        import uuid as _uuid

        await auth.set_authors(db, source, [_uuid.UUID(p["id"]) for p in people])
        await db.commit()
    db.add(
        AuditLog(
            actor="user",
            action="publication.pdf_downloaded",
            subject_table="publications",
            subject_id=str(pub.id),
            after={"source_id": str(source.id), "duplicate": result.duplicate},
        )
    )
    await db.commit()
    return {
        "source_id": str(source.id),
        "title": source.title,
        "duplicate": result.duplicate,
        "size_bytes": source.versions[-1].size_bytes if source.versions else None,
    }
