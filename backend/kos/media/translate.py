"""Reading a source in another language, beside its own.

A course spoken in English is transcribed in English: Whisper writes what is said, and
its translating mode only goes *to* English. On top of that, a citation has to be the
source's own words — ``locate_quote`` checks every quote character by character against
the fragment — so the transcript is never replaced. This stores a translation **beside**
it, for reading only: nothing cites it, nothing is extracted from it.

The unit is the line, not the fragment: a fragment of timed media carries one entry per
cue in ``loc_timeline``, and the player needs the translation to keep those timestamps.
One line in, one line out; a line the model leaves out keeps its original text and is
counted, so a half-done translation is visible instead of silent.
"""

import uuid
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kos.ai import service as ai
from kos.jobs.worker import JobContext, PermanentJobError, handler
from kos.models import (
    AIModel,
    AIRun,
    AITaskRoute,
    Job,
    JobStatus,
    SegmentTranslation,
    SourceSegment,
    SourceVersion,
)

KIND = "source.translate"
TASK = "translate"
# A whole video is about 9,000 characters, so most sources go in one call.
MAX_CALL_CHARS = 20_000
CHARS_PER_TOKEN = 3.5
PROMPT_OVERHEAD_CHARS = 2_000
LANGUAGES = {"es": "español", "en": "English"}


class LineOut(BaseModel):
    n: int
    text: str = ""


class TranslationOut(BaseModel):
    lines: list[LineOut] = Field(default_factory=list)


def lines_of(seg: SourceSegment) -> list[str]:
    """The fragment cut the way the player cuts it: one string per cue."""
    tl = seg.loc_timeline or []
    if not tl:
        return [seg.text]
    out = []
    for i, entry in enumerate(tl):
        start = int(entry[0])
        end = int(tl[i + 1][0]) if i + 1 < len(tl) else len(seg.text)
        out.append(seg.text[start:end])
    return out


async def segments_of(db: AsyncSession, version_id: uuid.UUID) -> list[SourceSegment]:
    return list(
        (
            await db.scalars(
                select(SourceSegment)
                .where(
                    SourceSegment.source_version_id == version_id,
                    SourceSegment.superseded_at.is_(None),
                )
                .order_by(SourceSegment.ordinal)
            )
        ).all()
    )


async def done_ids(db: AsyncSession, version_id: uuid.UUID, language: str) -> set[uuid.UUID]:
    rows = await db.scalars(
        select(SegmentTranslation.segment_id)
        .join(SourceSegment, SourceSegment.id == SegmentTranslation.segment_id)
        .where(
            SourceSegment.source_version_id == version_id,
            SegmentTranslation.language == language,
        )
    )
    return set(rows.all())


async def state(db: AsyncSession, version_id: uuid.UUID, language: str) -> dict[str, Any]:
    segs = await segments_of(db, version_id)
    done = await done_ids(db, version_id, language)
    job = await in_flight(db, version_id, language)
    return {
        "language": language,
        "segments": len(segs),
        "translated": len(done & {s.id for s in segs}),
        "running": str(job.id) if job else None,
    }


async def in_flight(db: AsyncSession, version_id: uuid.UUID, language: str) -> Job | None:
    return await db.scalar(
        select(Job)
        .where(
            Job.kind == KIND,
            Job.payload["source_version_id"].astext == str(version_id),
            Job.payload["language"].astext == language,
            Job.status.in_([JobStatus.pending, JobStatus.processing]),
        )
        .limit(1)
    )


async def estimate(db: AsyncSession, version_id: uuid.UUID, language: str) -> dict[str, Any]:
    """What is left to translate. The answer is about as long as the text sent."""
    segs = await segments_of(db, version_id)
    done = await done_ids(db, version_id, language)
    pending = [s for s in segs if s.id not in done]
    chars = sum(len(s.text) for s in pending)
    calls = max(1, -(-chars // MAX_CALL_CHARS)) if pending else 0
    route = await db.get(AITaskRoute, TASK)
    model = await db.get(AIModel, route.model_name) if route else None
    in_tok = int((chars + calls * PROMPT_OVERHEAD_CHARS) / CHARS_PER_TOKEN)
    out_tok = int(chars / CHARS_PER_TOKEN * 1.15)  # Spanish runs a little longer
    cost = None
    if model is not None and pending:
        cost = round(
            (in_tok * float(model.input_usd_per_mtok) + out_tok * float(model.output_usd_per_mtok))
            / 1_000_000,
            4,
        )
    return {
        "segments": len(pending),
        "lines": sum(len(lines_of(s)) for s in pending),
        "calls": calls,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "model": model.name if model else None,
        "cost_usd": cost,
    }


def translate_job(version_id: uuid.UUID, language: str) -> Job:
    return Job(
        kind=KIND,
        status=JobStatus.pending,
        max_attempts=3,
        payload={"source_version_id": str(version_id), "language": language},
    )


def _batches(segs: list[SourceSegment]) -> list[list[SourceSegment]]:
    out: list[list[SourceSegment]] = []
    cur: list[SourceSegment] = []
    size = 0
    for s in segs:
        if cur and size + len(s.text) > MAX_CALL_CHARS:
            out.append(cur)
            cur, size = [], 0
        cur.append(s)
        size += len(s.text)
    if cur:
        out.append(cur)
    return out


@handler(KIND, lane="ai")
async def translate_source(ctx: JobContext) -> dict[str, Any]:
    try:
        version_id = uuid.UUID(ctx.payload["source_version_id"])
        language = str(ctx.payload["language"])
    except (KeyError, ValueError):
        raise PermanentJobError("payload no válido") from None
    if language not in LANGUAGES:
        raise PermanentJobError(f"idioma no admitido: {language}")

    async with ctx.sessionmaker() as db:
        if await db.get(SourceVersion, version_id) is None:
            raise PermanentJobError("versión no encontrada")
        segs = await segments_of(db, version_id)
        done = await done_ids(db, version_id, language)
        pending = [s for s in segs if s.id not in done]
        if not pending:
            return {"translated": 0, "already": len(done), "missing_lines": 0}

        translated = missing = 0
        for batch in _batches(pending):
            # one numbered document with every line of the batch, so the model cannot
            # lose track of which line is which
            numbered: list[tuple[int, uuid.UUID, int, str]] = []
            for seg in batch:
                for i, text in enumerate(lines_of(seg)):
                    numbered.append((len(numbered) + 1, seg.id, i, text))
            body = "\n".join(f"{n}. {text.strip()}" for n, _sid, _i, text in numbered)
            try:
                result: TranslationOut = await ai.run_structured(
                    db,
                    task=TASK,
                    job_id=ctx.job_id,
                    prompt_key="translate_lines",
                    schema=TranslationOut,
                    instructions=f"Traduce las {len(numbered)} líneas al {LANGUAGES[language]}.",
                    documents=[ai.Document(ref="t1", label="líneas", text=body)],
                    variables={"language": LANGUAGES[language]},
                )
            except ai.ProviderFailure as exc:
                if exc.retryable and not ctx.is_last_attempt:
                    raise
                raise PermanentJobError(str(exc)) from None
            except ai.AIError as exc:
                raise PermanentJobError(f"{type(exc).__name__}: {exc}") from None

            got = {x.n: x.text.strip() for x in result.lines if x.text.strip()}
            run_id = await db.scalar(
                select(AIRun.id)
                .where(AIRun.job_id == ctx.job_id)
                .order_by(AIRun.created_at.desc())
                .limit(1)
            )
            by_segment: dict[uuid.UUID, list[str]] = {}
            for n, sid, _i, original in numbered:
                line = got.get(n)
                if line is None:
                    missing += 1
                    line = original.strip()  # a line left out keeps the original
                by_segment.setdefault(sid, []).append(line)
            for sid, lines in by_segment.items():
                db.add(
                    SegmentTranslation(
                        segment_id=sid,
                        language=language,
                        lines=lines,
                        origin="ai",
                        ai_run_id=run_id,
                    )
                )
                translated += 1
            await db.commit()  # saved per batch: a failure does not lose what is done

        total = await db.scalar(
            select(func.count())
            .select_from(SegmentTranslation)
            .join(SourceSegment, SourceSegment.id == SegmentTranslation.segment_id)
            .where(
                SourceSegment.source_version_id == version_id,
                SegmentTranslation.language == language,
            )
        )
        return {"translated": translated, "total": total or 0, "missing_lines": missing}
