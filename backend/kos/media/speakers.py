"""Telling apart who speaks in a transcript with several voices.

A recorded class, an interview or a round table arrives as one single stream of
text: every line reads as if one person said it. This gives each line a speaker.

There is no audio analysis here: the voices are told apart from the words
themselves (questions and answers, greetings, who teaches and who asks, names said
out loud), by the cheap model, in batches of lines, carrying the last lines of the
previous batch as context so a voice keeps its label through the whole recording.

What is written: a label per line (inside the fragment's timeline), the main
speaker of each fragment (so a citation says who said it) and the cast in
``source_speakers``. The cast starts unnamed on purpose: **the user** names each
voice and links it to a person of the Autores library. Nothing is attributed to a
real person on the model's word alone.
"""

import uuid
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kos.ai import service as ai
from kos.jobs.worker import JobContext, PermanentJobError, handler
from kos.models import (
    AIModel,
    AITaskRoute,
    AuditLog,
    Job,
    JobStatus,
    Person,
    SourceSegment,
    SourceSpeaker,
    SourceVersion,
)

SPEAKERS_KIND = "source.speakers"
MAX_SPEAKERS = 6
LABELS = [f"P{i + 1}" for i in range(MAX_SPEAKERS)]
LINES_PER_CALL = 120
CONTEXT_LINES = 8
MAX_LINE_CHARS = 600
PROMPT_OVERHEAD_CHARS = 3_000
OUTPUT_TOKENS_PER_LINE = 12


class SpeakerError(Exception):
    pass


# ---- structured output -----------------------------------------------------------------


class TurnOut(BaseModel):
    line: int
    speaker: str = Field(max_length=40)


class VoiceOut(BaseModel):
    label: str = Field(max_length=40)
    name: str | None = Field(default=None, max_length=200)
    role: str | None = Field(default=None, max_length=100)


class SpeakersOut(BaseModel):
    turns: list[TurnOut] = Field(default_factory=list)
    voices: list[VoiceOut] = Field(default_factory=list)


# ---- the lines of a transcript ---------------------------------------------------------


class Line:
    """One cue of the transcript: its text, its time and where it is."""

    __slots__ = ("index", "segment_id", "t_ms", "cue", "text", "speaker")

    def __init__(self, index: int, segment_id: uuid.UUID, cue: int, t_ms: int, text: str):
        self.index = index
        self.segment_id = segment_id
        self.cue = cue
        self.t_ms = t_ms
        self.text = text
        self.speaker: str | None = None


async def transcript_lines(db: AsyncSession, version_id: uuid.UUID) -> list[Line]:
    """The timed lines of a version, in order, as the player shows them."""
    segs = (
        await db.scalars(
            select(SourceSegment)
            .where(
                SourceSegment.source_version_id == version_id,
                SourceSegment.superseded_at.is_(None),
            )
            .order_by(SourceSegment.ordinal)
        )
    ).all()
    out: list[Line] = []
    for seg in segs:
        timeline = seg.loc_timeline or []
        for i, entry in enumerate(timeline):
            offset, t_ms = int(entry[0]), int(entry[1])
            end = int(timeline[i + 1][0]) if i + 1 < len(timeline) else len(seg.text)
            text = seg.text[offset:end].strip()
            if text:
                out.append(Line(len(out), seg.id, i, t_ms, text[:MAX_LINE_CHARS]))
    return out


def batches(lines: list[Line], size: int = LINES_PER_CALL) -> list[list[Line]]:
    return [lines[i : i + size] for i in range(0, len(lines), size)]


def render(lines: list[Line], *, with_speaker: bool = False) -> str:
    def one(line: Line) -> str:
        mark = f"[{line.speaker}] " if with_speaker and line.speaker else ""
        return f"L{line.index}: {mark}{line.text}"

    return "\n".join(one(line) for line in lines)


# ---- what it would cost ----------------------------------------------------------------


async def estimate(db: AsyncSession, version_id: uuid.UUID) -> dict[str, Any]:
    lines = await transcript_lines(db, version_id)
    calls = len(batches(lines))
    chars = sum(len(line.text) for line in lines) + calls * PROMPT_OVERHEAD_CHARS
    # the context lines travel twice
    chars += CONTEXT_LINES * max(calls - 1, 0) * 80
    route = await db.get(AITaskRoute, "speakers")
    model = await db.get(AIModel, route.model_name) if route else None
    in_tokens = chars / 3.5
    out_tokens = OUTPUT_TOKENS_PER_LINE * len(lines)
    cost = None
    if model is not None:
        cost = round(
            float(
                in_tokens * float(model.input_usd_per_mtok)
                + out_tokens * float(model.output_usd_per_mtok)
            )
            / 1_000_000,
            4,
        )
    return {
        "lines": len(lines),
        "calls": calls,
        "input_tokens": int(in_tokens),
        "output_tokens": int(out_tokens),
        "model": model.name if model else None,
        "cost_usd": cost,
    }


# ---- reading and writing the cast ------------------------------------------------------


def job(version_id: uuid.UUID) -> Job:
    return Job(
        kind=SPEAKERS_KIND,
        status=JobStatus.pending,
        max_attempts=2,
        payload={"source_version_id": str(version_id)},
    )


async def in_flight(db: AsyncSession, version_id: uuid.UUID) -> bool:
    return bool(
        await db.scalar(
            select(Job.id)
            .where(
                Job.kind == SPEAKERS_KIND,
                Job.payload["source_version_id"].astext == str(version_id),
                Job.status.in_([JobStatus.pending, JobStatus.processing]),
            )
            .limit(1)
        )
    )


def speaker_out(s: SourceSpeaker, person: Person | None = None) -> dict[str, Any]:
    return {
        "id": str(s.id),
        "label": s.label,
        "name": s.name,
        "role": s.role,
        "lines": s.lines,
        "origin": s.origin,
        "person": {"id": str(person.id), "name": person.name} if person else None,
        "display": s.name or s.label,
    }


async def cast(db: AsyncSession, version_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = (
        await db.scalars(
            select(SourceSpeaker)
            .where(SourceSpeaker.source_version_id == version_id)
            .order_by(SourceSpeaker.position)
        )
    ).all()
    out = []
    for s in rows:
        person = await db.get(Person, s.person_id) if s.person_id else None
        out.append(speaker_out(s, person))
    return out


async def rename(
    db: AsyncSession,
    speaker: SourceSpeaker,
    *,
    name: str | None = None,
    role: str | None = None,
    person_id: uuid.UUID | None = None,
    link_person: bool = False,
) -> SourceSpeaker:
    """The user names a voice and, if they want, links it to a person of Autores.
    The fragments of that voice show the name from then on."""
    before = {"name": speaker.name, "role": speaker.role}
    if name is not None:
        speaker.name = " ".join(name.split())[:200] or None
    if role is not None:
        speaker.role = " ".join(role.split())[:100] or None
    if link_person:
        if person_id is not None and await db.get(Person, person_id) is None:
            raise SpeakerError("persona no encontrada")
        speaker.person_id = person_id
    speaker.origin = "user"
    # the fragments of this voice carry the name that is shown
    await db.execute(
        update(SourceSegment)
        .where(
            SourceSegment.source_version_id == speaker.source_version_id,
            SourceSegment.speaker.in_([speaker.label, before["name"] or speaker.label]),
        )
        .values(speaker=speaker.name or speaker.label)
    )
    db.add(
        AuditLog(
            actor="user",
            action="speaker.named",
            subject_table="source_speakers",
            subject_id=str(speaker.id),
            before=before,
            after={
                "name": speaker.name,
                "role": speaker.role,
                "person_id": str(speaker.person_id) if speaker.person_id else None,
            },
        )
    )
    return speaker


async def apply(db: AsyncSession, version_id: uuid.UUID, lines: list[Line]) -> dict[str, Any]:
    """Write the labels: one per line (in the fragment's timeline), the main voice of
    each fragment, and the cast. Names the user already gave are kept."""
    kept = {
        s.label: s
        for s in (
            await db.scalars(
                select(SourceSpeaker).where(SourceSpeaker.source_version_id == version_id)
            )
        ).all()
    }
    counts: dict[str, int] = {}
    per_segment: dict[uuid.UUID, dict[str, int]] = {}
    per_segment_cues: dict[uuid.UUID, dict[int, str]] = {}
    for line in lines:
        if not line.speaker:
            continue
        counts[line.speaker] = counts.get(line.speaker, 0) + 1
        per_segment.setdefault(line.segment_id, {})
        per_segment[line.segment_id][line.speaker] = (
            per_segment[line.segment_id].get(line.speaker, 0) + 1
        )
        per_segment_cues.setdefault(line.segment_id, {})[line.cue] = line.speaker
    if not counts:
        raise SpeakerError("no se pudo asignar ninguna línea a un hablante")

    order = sorted(counts, key=lambda label: (-counts[label], label))
    await db.execute(
        delete(SourceSpeaker).where(
            SourceSpeaker.source_version_id == version_id,
            SourceSpeaker.label.not_in(order),
            SourceSpeaker.origin == "ai",
        )
    )
    name_of: dict[str, str] = {}
    for position, label in enumerate(order):
        speaker = kept.get(label)
        if speaker is None:
            speaker = SourceSpeaker(source_version_id=version_id, label=label, origin="ai")
            db.add(speaker)
        speaker.position = position
        speaker.lines = counts[label]
        if speaker.name:
            name_of[label] = speaker.name
    await db.flush()

    for segment_id, cues in per_segment_cues.items():
        seg = await db.get(SourceSegment, segment_id)
        if seg is None:
            continue
        timeline = seg.loc_timeline or []
        seg.loc_timeline = [
            [int(entry[0]), int(entry[1])] + ([cues[i]] if i in cues else [])
            for i, entry in enumerate(timeline)
        ]
        tally = per_segment.get(segment_id) or {}
        if tally:
            main = max(tally, key=lambda label: (tally[label], -order.index(label)))
            seg.speaker = name_of.get(main, main)
    return {
        "speakers": len(order),
        "lines": len(lines),
        "assigned": sum(counts.values()),
        "labels": {label: counts[label] for label in order},
    }


# ---- the job ---------------------------------------------------------------------------


def _normalise(label: str, allowed: set[str]) -> str | None:
    """A label as the model wrote it («p2», «Speaker 2», «P2») to one of ours."""
    raw = label.strip().upper().replace("SPEAKER", "P").replace("HABLANTE", "P")
    raw = raw.replace("PONENTE", "P").replace(" ", "").replace("_", "").replace("-", "")
    if raw in allowed:
        return raw
    digits = "".join(c for c in raw if c.isdigit())
    candidate = f"P{digits}" if digits else None
    return candidate if candidate in allowed else None


def assign(batch: list[Line], result: SpeakersOut, allowed: set[str]) -> int:
    by_index = {line.index: line for line in batch}
    done = 0
    for turn in result.turns:
        line = by_index.get(turn.line)
        label = _normalise(turn.speaker, allowed)
        if line is not None and label is not None and line.speaker is None:
            line.speaker = label
            done += 1
    # a line the model skipped keeps the previous speaker: silence is not a new voice
    last: str | None = None
    for line in batch:
        if line.speaker:
            last = line.speaker
        elif last:
            line.speaker = last
    return done


@handler(SPEAKERS_KIND, lane="ai")
async def detect_speakers(ctx: JobContext) -> dict[str, Any]:
    try:
        version_id = uuid.UUID(ctx.payload["source_version_id"])
    except (KeyError, ValueError):
        raise PermanentJobError("payload sin source_version_id válido") from None
    async with ctx.sessionmaker() as db:
        version = await db.get(SourceVersion, version_id)
        if version is None:
            raise PermanentJobError("no existe esa versión")
        lines = await transcript_lines(db, version_id)
    if not lines:
        raise PermanentJobError(
            "esta fuente no tiene una transcripción con tiempos (¿es un audio o vídeo ya"
            " procesado?)"
        )
    allowed = set(LABELS)
    groups = batches(lines)
    voices: dict[str, VoiceOut] = {}
    for i, group in enumerate(groups):
        if await ctx.cancelled():
            break
        context = lines[max(group[0].index - CONTEXT_LINES, 0) : group[0].index]
        instructions = f"Di quién habla en las líneas L{group[0].index} a L{group[-1].index}." + (
            f" Las líneas L{context[0].index} a L{context[-1].index} ya tienen"
            " hablante asignado: mantén esas etiquetas."
            if context
            else ""
        )
        documents = [
            ai.Document(
                ref=f"t{i}",
                label="transcripción",
                text=(render(context, with_speaker=True) + "\n" if context else "") + render(group),
            )
        ]
        async with ctx.sessionmaker() as db:
            try:
                result: SpeakersOut = await ai.run_structured(
                    db,
                    task="speakers",
                    job_id=ctx.job_id,
                    prompt_key="detect_speakers",
                    schema=SpeakersOut,
                    instructions=instructions,
                    documents=documents,
                    variables={"labels": ", ".join(LABELS)},
                )
            except ai.ProviderFailure as exc:
                if exc.retryable and not ctx.is_last_attempt:
                    raise
                raise PermanentJobError(str(exc)) from None
            except ai.AIError as exc:
                raise PermanentJobError(f"{type(exc).__name__}: {exc}") from None
        assign(group, result, allowed)
        for voice in result.voices:
            label = _normalise(voice.label, allowed)
            if label and label not in voices and (voice.name or voice.role):
                voices[label] = voice
        await ctx.progress((i + 1) / len(groups))

    async with ctx.sessionmaker() as db:
        try:
            summary = await apply(db, version_id, lines)
        except SpeakerError as exc:
            raise PermanentJobError(str(exc)) from None
        # what the transcript itself said about each voice, as a suggestion to accept
        for label, voice in voices.items():
            speaker = await db.scalar(
                select(SourceSpeaker).where(
                    SourceSpeaker.source_version_id == version_id,
                    SourceSpeaker.label == label,
                )
            )
            if speaker is not None and speaker.origin == "ai":
                speaker.role = (voice.role or "").strip()[:100] or None
                if voice.name and not speaker.name:
                    speaker.name = voice.name.strip()[:200] or None
        db.add(
            AuditLog(
                actor="ai",
                action="source.speakers",
                subject_table="source_versions",
                subject_id=str(version_id),
                after=summary,
            )
        )
        await db.commit()
    return summary


async def with_names(db: AsyncSession, version_id: uuid.UUID) -> dict[str, str]:
    """Label → what to show («P1» → «Ibon Suberbiola»)."""
    rows = (
        await db.execute(
            select(SourceSpeaker.label, SourceSpeaker.name).where(
                SourceSpeaker.source_version_id == version_id
            )
        )
    ).all()
    return {label: (name or label) for label, name in rows}


async def has_speakers(db: AsyncSession, version_id: uuid.UUID) -> int:
    return (
        await db.scalar(
            select(func.count())
            .select_from(SourceSpeaker)
            .where(SourceSpeaker.source_version_id == version_id)
        )
        or 0
    )
