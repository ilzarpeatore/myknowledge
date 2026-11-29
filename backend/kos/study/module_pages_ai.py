"""«Redactar con IA» for a module: its page written from the claims of its lessons.

Only the module sheet is sent (its lessons in order and the sheet of each of its
most-cited concepts, restricted to the module's own materials), so the page says what
*that module* says — not what a search happens to find, and not the transcripts again.
The assembling and the quote checking are the concept page's: a citation survives only
if its quote is found literally in the fragment it names, and a paragraph left without
any is kept but counted, with the note saying so.
"""

import uuid
from typing import Any

from sqlalchemy import select

from kos.ai import query as aq
from kos.ai import service as ai
from kos.jobs.worker import JobContext, PermanentJobError, handler
from kos.knowledge import pages
from kos.knowledge.pages_ai import PageOut, assemble
from kos.models import AIRun, CourseModule
from kos.study import module_pages as mp


@handler(mp.PAGE_KIND, lane="ai")
async def write_module_page(ctx_job: JobContext) -> dict[str, Any]:
    try:
        module_id = uuid.UUID(ctx_job.payload["module_id"])
    except (KeyError, ValueError):
        raise PermanentJobError("payload no válido") from None
    async with ctx_job.sessionmaker() as db:
        module = await db.get(CourseModule, module_id)
        if module is None:
            raise PermanentJobError("módulo no encontrado")
        claim_ids = await mp.live_claim_ids(db, module.id)
        if len(claim_ids) < mp.MIN_CLAIMS:
            raise PermanentJobError(
                "el módulo tiene muy pocas afirmaciones para una página: extrae primero el "
                "conocimiento de sus materiales"
            )
        ctx = aq.Context()
        sheet = await mp.sheet(db, module, ctx)
        docs = [ai.Document(ref="k1", label="ficha del módulo", text=sheet)] + [
            ai.Document(ref=r, label=aq._label(f), text=f["text"]) for r, f in ctx.fragments.items()
        ]
        try:
            result: PageOut = await ai.run_structured(
                db,
                task=pages.TASK,
                job_id=ctx_job.job_id,
                prompt_key="module_page",
                schema=PageOut,
                instructions=f"Escribe la página del módulo «{module.title}».",
                documents=docs,
                variables={"module": module.title},
            )
        except ai.ProviderFailure as exc:
            if exc.retryable and not ctx_job.is_last_attempt:
                raise
            raise PermanentJobError(str(exc)) from None
        except ai.AIError as exc:
            raise PermanentJobError(f"{type(exc).__name__}: {exc}") from None
        run_id = await db.scalar(
            select(AIRun.id)
            .where(AIRun.job_id == ctx_job.job_id)
            .order_by(AIRun.created_at.desc())
            .limit(1)
        )
        body, citations, stats = assemble(result, ctx)
        if not body or not citations:
            raise PermanentJobError(
                "la IA no devolvió ningún párrafo con una cita que se encuentre en tus fuentes"
            )
        note = (result.note or "").strip()
        if stats["uncited_paragraphs"]:
            note = (note + " " if note else "") + (
                f"{stats['uncited_paragraphs']} párrafo(s) sin ninguna cita que se encuentre "
                "literalmente en tus fuentes: compruébalos o bórralos antes de aceptar."
            )
        try:
            r = await mp.propose(
                db,
                module,
                body=body,
                citations=citations,
                claim_ids=claim_ids,
                origin="ai",
                note=note,
                ai_run_id=run_id,
            )
        except mp.PageError as exc:
            raise PermanentJobError(str(exc)) from None
        await db.commit()
        return {"revision_id": str(r.id), **stats, "citations": len(citations)}
