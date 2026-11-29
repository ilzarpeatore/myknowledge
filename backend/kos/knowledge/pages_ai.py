"""«Redactar con IA»: a concept page written from its claims, every paragraph cited.

Only the concept sheet is sent (its claims and the fragments that support them): the
page says what *your library* says, not what a search happens to find. A citation is
kept only if its quote is found literally in the fragment it names; a paragraph left
without any is kept but counted, and the note says so.
"""

import uuid
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select

from kos.ai import query as aq
from kos.ai import service as ai
from kos.jobs.worker import JobContext, PermanentJobError, handler
from kos.knowledge import pages
from kos.knowledge.extraction import locate_quote
from kos.models import AIRun, Entity


class CitationOut(BaseModel):
    fragment: str
    quote: str


class ParagraphOut(BaseModel):
    text: str
    citations: list[CitationOut] = Field(default_factory=list)


class SectionOut(BaseModel):
    heading: str
    paragraphs: list[ParagraphOut] = Field(default_factory=list)


class PageOut(BaseModel):
    sections: list[SectionOut] = Field(default_factory=list)
    note: str | None = None


def assemble(result: PageOut, ctx: aq.Context) -> tuple[str, list[dict[str, Any]], dict[str, int]]:
    """Markdown with [n] marks, the verified citations, and what was dropped."""
    citations: list[dict[str, Any]] = []
    index: dict[tuple[str, str], int] = {}
    stats = {"paragraphs": 0, "uncited_paragraphs": 0, "dropped_citations": 0}
    parts: list[str] = []
    for sec in result.sections:
        paras: list[str] = []
        for p in sec.paragraphs:
            text = " ".join(p.text.split())
            if not text:
                continue
            marks: list[int] = []
            for c in p.citations:
                frag = ctx.fragments.get(c.fragment.strip())
                found = locate_quote(frag["text"], c.quote) if frag else None
                if not found:
                    stats["dropped_citations"] += 1
                    continue
                start, exact = found
                key = (frag["segment_id"], exact)
                if key not in index:
                    citations.append(
                        {
                            "segment_id": frag["segment_id"],
                            "quote": exact,
                            "char_start": start,
                            "source_id": frag["source_id"],
                            "source_title": frag["source_title"],
                            "version_id": frag["version_id"],
                            "mime": frag["mime"],
                            "label": aq._label(frag),
                            **{
                                k: frag.get(k)
                                for k in ("page", "slide", "t_ms")
                                if frag.get(k) is not None
                            },
                        }
                    )
                    index[key] = len(citations)
                if index[key] not in marks:
                    marks.append(index[key])
            stats["paragraphs"] += 1
            if not marks:
                stats["uncited_paragraphs"] += 1
            paras.append(text + "".join(f" [{n}]" for n in marks))
        if paras:
            heading = " ".join(sec.heading.split()).lstrip("#").strip() or "Sin título"
            parts.append(f"## {heading}\n\n" + "\n\n".join(paras))
    return "\n\n".join(parts), citations, stats


@handler(pages.PAGE_KIND, lane="ai")
async def write_page(ctx_job: JobContext) -> dict[str, Any]:
    try:
        entity_id = uuid.UUID(ctx_job.payload["entity_id"])
    except (KeyError, ValueError):
        raise PermanentJobError("payload no válido") from None
    async with ctx_job.sessionmaker() as db:
        entity = await db.get(Entity, entity_id)
        if entity is None or entity.status == "merged":
            raise PermanentJobError("concepto no encontrado")
        claim_ids = await pages.live_claim_ids(db, entity.id)
        if len(claim_ids) < pages.MIN_CLAIMS:
            raise PermanentJobError("el concepto tiene muy pocas afirmaciones para una página")
        ctx = aq.Context()
        sheet = await aq.concept_sheet(db, entity, ctx)
        docs = [ai.Document(ref="k1", label="ficha de concepto", text=sheet)] + [
            ai.Document(ref=r, label=aq._label(f), text=f["text"]) for r, f in ctx.fragments.items()
        ]
        try:
            result: PageOut = await ai.run_structured(
                db,
                task=pages.TASK,
                job_id=ctx_job.job_id,
                prompt_key="concept_page",
                schema=PageOut,
                instructions=f"Escribe la página de «{entity.canonical_name}».",
                documents=docs,
                variables={"concept": entity.canonical_name},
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
            r = await pages.propose(
                db,
                entity,
                body=body,
                citations=citations,
                claim_ids=claim_ids,
                origin="ai",
                note=note,
                ai_run_id=run_id,
            )
        except pages.PageError as exc:
            raise PermanentJobError(str(exc)) from None
        await db.commit()
        return {"revision_id": str(r.id), **stats, "citations": len(citations)}
