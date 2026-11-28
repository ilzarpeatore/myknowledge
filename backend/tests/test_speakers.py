"""Telling apart who speaks in a transcript with several voices.

The model is replaced by a fake that assigns speakers the way a real one would
(questions to one voice, answers to the other). What is checked: the lines of the
transcript, the batches with their context, what is written (label per line, main
voice of each fragment, the cast), naming a voice and linking it to an author, and
that nothing is attributed to a real person on the model's word alone.
"""

import pytest
from sqlalchemy import select

from kos.ai import providers
from kos.ai.providers import ProviderResult, Usage
from kos.media import speakers as sp
from kos.media import transcribe as tr
from kos.models import SourceSegment, SourceSpeaker

from .test_knowledge import run_jobs
from .test_media import MP3

LINES = [
    "Bienvenidos al podcast, hoy hablamos de fuerza con Ibon Suberbiola.",
    "Muchas gracias por invitarme.",
    "¿Cuántas series semanales recomiendas?",
    "Entre diez y veinte series por grupo muscular, repartidas en dos sesiones.",
    "¿Y si alguien entrena solo una vez por semana?",
    "Entonces conviene subir el volumen de esa sesión y cuidar la proximidad al fallo.",
]


class FakeSpeech:
    """One cue per line of LINES, 20 s apart, in a single section."""

    def __init__(self, lines=LINES):
        self.lines = lines
        self.total_ms = 20_000 * (len(lines) + 1)
        self.calls = []

    def section(self, path, start_ms, total_ms, language=None):
        self.calls.append(start_ms)
        cues = [
            [20_000 * (i + 1), 20_000 * (i + 1) + 8_000, text] for i, text in enumerate(self.lines)
        ]
        return tr.Section(0, total_ms, cues, "es")


@pytest.fixture
def speech(monkeypatch):
    fake = FakeSpeech()
    monkeypatch.setattr(tr, "available", lambda: True)
    monkeypatch.setattr(tr, "probe_duration_ms", lambda path: fake.total_ms)
    monkeypatch.setattr(tr, "transcribe_section", lambda *a: fake.section(*a))
    return fake


class Model:
    """Assigns P1 to the questions and the welcome, P2 to the answers, and says what
    the transcript itself reveals about each voice."""

    def __init__(self):
        self.calls = []

    async def complete_structured(self, **kw):
        self.calls.append(kw)
        text = "\n".join(block["text"] for block in kw["user_content"] if block["type"] == "text")
        turns = []
        for raw in text.split("\n"):
            if not raw.startswith("L") or ": " not in raw:
                continue
            number, body = raw.split(": ", 1)
            try:
                index = int(number[1:])
            except ValueError:
                continue
            asked = "[P" not in body  # the context lines already carry their label
            if not asked:
                continue
            is_host = body.strip().startswith("¿") or body.startswith("Bienvenidos")
            turns.append(sp.TurnOut(line=index, speaker="P1" if is_host else "p2"))
        return ProviderResult(
            parsed=sp.SpeakersOut(
                turns=turns,
                voices=[
                    sp.VoiceOut(label="P1", role="entrevistador"),
                    sp.VoiceOut(label="P2", name="Ibon Suberbiola", role="invitado"),
                ],
            ),
            stop_reason="end_turn",
            model_served="claude-haiku-5-5",
            usage=Usage(input_tokens=900, output_tokens=120),
            request_id="req",
        )


@pytest.fixture
async def recording(auth_client, speech):
    r = await auth_client.post("/api/sources", files={"file": ("clase.mp3", MP3)})
    assert r.status_code == 200, r.text
    source = r.json()["source"]
    await run_jobs()
    full = (await auth_client.get(f"/api/sources/{source['id']}")).json()
    return full


def test_the_transcript_is_read_line_by_line(recording):
    assert recording["status"] == "ready"


async def test_the_lines_of_the_transcript_keep_their_time_and_fragment(recording, auth_client, db):
    version = recording["versions"][-1]["id"]
    lines = await sp.transcript_lines(db, __import__("uuid").UUID(version))
    assert [line.text for line in lines] == LINES
    assert lines[0].t_ms == 20_000 and lines[1].t_ms == 40_000
    assert lines[0].index == 0 and lines[0].segment_id


def test_a_label_written_in_another_way_is_understood():
    allowed = set(sp.LABELS)
    assert sp._normalise("p2", allowed) == "P2"
    assert sp._normalise("Speaker 3", allowed) == "P3"
    assert sp._normalise("Ponente 1", allowed) == "P1"
    assert sp._normalise("Hablante_2", allowed) == "P2"
    assert sp._normalise("el profesor", allowed) is None  # not a label: ignored
    assert sp._normalise("P99", allowed) is None  # beyond the labels offered


async def test_who_speaks_is_detected_named_and_shown_in_the_transcript(
    recording, auth_client, db, monkeypatch
):
    model = Model()
    monkeypatch.setattr(providers, "get_provider", lambda: model)
    sid, vid = recording["id"], recording["versions"][-1]["id"]

    before = (await auth_client.get(f"/api/sources/{sid}/versions/{vid}/speakers")).json()
    assert before["speakers"] == [] and before["in_flight"] is False
    assert before["estimate"]["lines"] == len(LINES)
    assert before["estimate"]["calls"] == 1 and before["estimate"]["cost_usd"] > 0
    assert before["estimate"]["model"]

    r = await auth_client.post(f"/api/sources/{sid}/versions/{vid}/speakers")
    assert r.status_code == 202, r.text
    assert (
        await auth_client.post(f"/api/sources/{sid}/versions/{vid}/speakers")
    ).status_code == 409  # already running
    await run_jobs()
    assert len(model.calls) == 1

    out = (await auth_client.get(f"/api/sources/{sid}/versions/{vid}/speakers")).json()
    cast = out["speakers"]
    assert [s["label"] for s in cast] == ["P1", "P2"]
    assert sum(s["lines"] for s in cast) == len(LINES)
    # the name the transcript itself said is offered, but no person is linked
    guest = next(s for s in cast if s["label"] == "P2")
    assert guest["name"] == "Ibon Suberbiola" and guest["role"] == "invitado"
    assert guest["person"] is None and guest["origin"] == "ai"

    lines = (await auth_client.get(f"/api/sources/{sid}/versions/{vid}/transcript")).json()
    assert [line["speaker"] for line in lines] == ["P1", "P2", "P1", "P2", "P1", "P2"]
    assert lines[1]["speaker_name"] == "Ibon Suberbiola"

    # each fragment keeps its main voice, for the citations
    segs = (
        await db.scalars(
            select(SourceSegment)
            .where(SourceSegment.source_version_id == __import__("uuid").UUID(vid))
            .order_by(SourceSegment.ordinal)
        )
    ).all()
    assert any(s.speaker for s in segs)


async def test_the_user_names_a_voice_and_links_it_to_an_author(
    recording, auth_client, db, monkeypatch
):
    monkeypatch.setattr(providers, "get_provider", lambda: Model())
    sid, vid = recording["id"], recording["versions"][-1]["id"]
    await auth_client.post(f"/api/sources/{sid}/versions/{vid}/speakers")
    await run_jobs()
    cast = (await auth_client.get(f"/api/sources/{sid}/versions/{vid}/speakers")).json()["speakers"]
    host = next(s for s in cast if s["label"] == "P1")
    person = (await auth_client.post("/api/persons", json={"name": "Marta Ruiz"})).json()

    r = await auth_client.patch(
        f"/api/sources/{sid}/speakers/{host['id']}",
        json={"name": "Marta Ruiz", "person_id": person["id"]},
    )
    assert r.status_code == 200, r.text
    named = next(s for s in r.json()["speakers"] if s["label"] == "P1")
    assert named["name"] == "Marta Ruiz" and named["person"]["name"] == "Marta Ruiz"
    assert named["origin"] == "user"  # the user decided it

    lines = (await auth_client.get(f"/api/sources/{sid}/versions/{vid}/transcript")).json()
    assert lines[0]["speaker_name"] == "Marta Ruiz"
    row = await db.scalar(
        select(SourceSpeaker).where(SourceSpeaker.id == __import__("uuid").UUID(host["id"]))
    )
    await db.refresh(row)
    assert row.person_id is not None

    # asking again keeps the name the user gave
    monkeypatch.setattr(providers, "get_provider", lambda: Model())
    await auth_client.post(f"/api/sources/{sid}/versions/{vid}/speakers")
    await run_jobs()
    again = (await auth_client.get(f"/api/sources/{sid}/versions/{vid}/speakers")).json()
    assert next(s for s in again["speakers"] if s["label"] == "P1")["name"] == "Marta Ruiz"


async def test_a_source_without_a_timed_transcript_is_refused(auth_client):
    r = await auth_client.post(
        "/api/sources", files={"file": ("apuntes.md", b"# Apuntes\n\nTexto sin tiempos.\n")}
    )
    source = r.json()["source"]
    await run_jobs()
    full = (await auth_client.get(f"/api/sources/{source['id']}")).json()
    vid = full["versions"][-1]["id"]
    out = (await auth_client.get(f"/api/sources/{source['id']}/versions/{vid}/speakers")).json()
    assert out["estimate"]["lines"] == 0
    r = await auth_client.post(f"/api/sources/{source['id']}/versions/{vid}/speakers")
    assert r.status_code == 409 and "transcríbela" in r.json()["detail"]
