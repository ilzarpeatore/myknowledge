"""Importing from other tools: a bibliography from a reference manager (Zotero,
Mendeley, EndNote: ``.bib``, ``.ris`` or the ``.zip`` with the attachments) and the
highlights of an e-reader (Kindle's ``My Clippings.txt``, a Readwise export).

Both work the same way: the file is checked first («qué haría»), nothing is written
until the user confirms, and importing twice never duplicates anything.
"""

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, UploadFile, status

from kos.api.deps import DbDep, SettingsDep, UserDep
from kos.library.blobstore import CHUNK, TooLarge, get_store
from kos.library.highlight_import import HighlightImportError
from kos.library.highlight_import import run_import as run_highlight_import
from kos.references.bibimport import ImportError_
from kos.references.bibimport import run_import as run_bib_import

router = APIRouter(prefix="/api/imports", tags=["imports"])

# A bibliography file (or a zip with the PDFs) is capped separately from a source
# upload: the whole export travels in one request.
MAX_IMPORT_MB = 2000


async def _staged(file: UploadFile, max_mb: int):
    async def chunks():
        while data := await file.read(CHUNK):
            yield data

    try:
        return await get_store().stage(chunks(), max_mb * 1024 * 1024)
    except TooLarge:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE, f"supera el límite de {max_mb} MB"
        ) from None


@router.post("/bibliography")
async def import_bibliography(
    file: UploadFile,
    db: DbDep,
    s: SettingsDep,
    _: UserDep,
    dry_run: Annotated[bool, Form()] = True,
    import_files: Annotated[bool, Form()] = True,
):
    """Import a ``.bib``/``.ris`` file, or a Zotero ``.zip`` with its attachments.

    ``dry_run`` (the default) only reports what the import would do. Each record
    becomes a study with its authors as people; its attached file is uploaded and
    linked to it, and the references already found in your documents that are that
    work are linked too."""
    staged = await _staged(file, min(MAX_IMPORT_MB, max(s.max_upload_mb, 50)))
    try:
        return await run_bib_import(
            db,
            get_store(),
            Path(staged.path),
            file.filename,
            import_files=import_files,
            dry_run=dry_run,
            max_bytes=s.max_upload_mb * 1024 * 1024,
        )
    except ImportError_ as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    finally:
        staged.discard()


@router.post("/highlights")
async def import_highlights(
    file: UploadFile,
    db: DbDep,
    s: SettingsDep,
    _: UserDep,
    dry_run: Annotated[bool, Form()] = True,
    source_id: Annotated[str | None, Form()] = None,
    create_missing: Annotated[bool, Form()] = False,
):
    """Import highlights from a Kindle (``My Clippings.txt``) or a Readwise export
    (CSV or JSON). Each book is matched to a source of your library by title and
    author; with ``source_id`` every highlight goes to that source, and with
    ``create_missing`` a book that is not in the library is created as a source
    without a file so its highlights have a place."""
    staged = await _staged(file, 64)
    try:
        return await run_highlight_import(
            db,
            Path(staged.path),
            file.filename,
            dry_run=dry_run,
            source_id=source_id or None,
            create_missing=create_missing,
        )
    except HighlightImportError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    finally:
        staged.discard()
