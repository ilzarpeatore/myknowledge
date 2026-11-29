"""Leer una fuente en español junto a su idioma original.

Lo que se comprueba: que el original NO se toca (las citas son las palabras del
ponente), que la traducción va línea a línea conservando los tiempos, que una línea
que el modelo se deja conserva su texto original y se cuenta, y que es reanudable.
"""

import uuid

from sqlalchemy import select

import kos.media.translate  # noqa: F401  (registers the source.translate handler)
from kos.ai import providers
from kos.ai.providers import ProviderResult, Usage
from kos.media import translate as tr
from kos.models import SegmentTranslation, SourceSegment, SourceVersion

from .test_knowledge import run_jobs
from .test_study import docs_in

VTT = """WEBVTT

00:00:00.000 --> 00:00:03.000
The stretch-shortening cycle stores elastic energy.

00:00:03.000 --> 00:00:06.000
One high intensity contact needs more recovery.

00:00:06.000 --> 00:00:09.000
Keep the RIR at two for this block.
"""


class Model:
    """Traduce marcando cada línea, y se deja la última sin traducir a propósito."""

    def __init__(self, skip_last=False):
        self.calls = []
        self.skip_last = skip_last

    async def complete_structured(self, **kw):
        self.calls.append(kw)
        # el proveedor recibe `user_content`, no los Document: docs_in lo desenvuelve
        body = docs_in(kw)["t1"]
        ns = [int(line.split(".", 1)[0]) for line in body.splitlines() if line.strip()]
        if self.skip_last:
            ns = ns[:-1]
        parsed = tr.TranslationOut(
            lines=[tr.LineOut(n=n, text=f"linea {n} en espanol") for n in ns]
        )
        return ProviderResult(
            parsed=parsed,
            stop_reason="end_turn",
            model_served="claude-haiku-5-5",
            usage=Usage(input_tokens=500, output_tokens=500),
            request_id="req",
        )


async def subtitles(client, name="clase.vtt"):
    r = await client.post("/api/sources", files={"file": (name, VTT.encode())})
    assert r.status_code == 200, r.text
    return r.json()["source"]


async def test_the_translation_is_read_beside_the_original(auth_client, db, monkeypatch):
    model = Model()
    monkeypatch.setattr(providers, "get_provider", lambda: model)
    src = await subtitles(auth_client)
    await run_jobs()
    version = await db.scalar(
        select(SourceVersion).where(SourceVersion.source_id == uuid.UUID(src["id"]))
    )
    assert version is not None
    base = f"/api/sources/{src['id']}/versions/{version.id}"

    original = (await auth_client.get(f"{base}/transcript")).json()
    assert len(original) == 3
    assert "stretch-shortening cycle" in original[0]["text"].lower()
    times = [line["t_ms"] for line in original]

    st = (await auth_client.get(f"{base}/translation?language=es")).json()
    assert st["translated"] == 0 and st["estimate"]["lines"] == 3
    assert st["estimate"]["segments"] >= 1

    r = await auth_client.post(f"{base}/translation", json={"language": "es"})
    assert r.status_code == 202, r.text
    await run_jobs()
    assert len(model.calls) == 1

    # el original sigue intacto: las citas apuntan a él
    again = (await auth_client.get(f"{base}/transcript")).json()
    assert [line["text"] for line in again] == [line["text"] for line in original]
    rows = await db.scalars(
        select(SourceSegment.text).where(SourceSegment.source_version_id == version.id)
    )
    assert all("stretch" in t.lower() or "RIR" in t for t in rows.all())

    # y en español vienen las traducciones, con los mismos tiempos
    spanish = (await auth_client.get(f"{base}/transcript?language=es")).json()
    assert [line["t_ms"] for line in spanish] == times
    assert [line["text"] for line in spanish] == [
        "linea 1 en espanol",
        "linea 2 en espanol",
        "linea 3 en espanol",
    ]

    st = (await auth_client.get(f"{base}/translation?language=es")).json()
    assert st["translated"] == st["segments"] and st["estimate"]["segments"] == 0
    # nada que traducir: no se encola otra vez
    assert (
        await auth_client.post(f"{base}/translation", json={"language": "es"})
    ).status_code == 409


async def test_a_line_the_model_leaves_out_keeps_the_original(auth_client, db, monkeypatch):
    model = Model(skip_last=True)
    monkeypatch.setattr(providers, "get_provider", lambda: model)
    src = await subtitles(auth_client, "otra.vtt")
    await run_jobs()
    version = await db.scalar(
        select(SourceVersion).where(SourceVersion.source_id == uuid.UUID(src["id"]))
    )
    base = f"/api/sources/{src['id']}/versions/{version.id}"
    await auth_client.post(f"{base}/translation", json={"language": "es"})
    await run_jobs()
    spanish = (await auth_client.get(f"{base}/transcript?language=es")).json()
    assert spanish[0]["text"] == "linea 1 en espanol"
    # la que el modelo no devolvió se queda como estaba, no vacía
    assert "RIR" in spanish[-1]["text"]
    # guardadas las tres líneas, repartidas como esté repartido el VTT en fragmentos
    rows = (
        await db.scalars(select(SegmentTranslation).where(SegmentTranslation.language == "es"))
    ).all()
    assert rows and sum(len(r.lines) for r in rows) == 3


async def test_an_unknown_language_is_refused(auth_client, db):
    src = await subtitles(auth_client, "tercera.vtt")
    await run_jobs()
    version = await db.scalar(
        select(SourceVersion).where(SourceVersion.source_id == uuid.UUID(src["id"]))
    )
    base = f"/api/sources/{src['id']}/versions/{version.id}"
    assert (await auth_client.get(f"{base}/translation?language=zz")).status_code == 400
    r = await auth_client.post(f"{base}/translation", json={"language": "zz"})
    assert r.status_code == 400


def test_the_lines_are_cut_where_the_player_cuts_them():
    seg = SourceSegment(
        source_version_id=uuid.uuid4(),
        ordinal=0,
        text="Uno. Dos. Tres.",
        token_count=4,
        loc_timeline=[[0, 0], [5, 1000], [10, 2000]],
    )
    assert tr.lines_of(seg) == ["Uno. ", "Dos. ", "Tres."]
    plain = SourceSegment(
        source_version_id=uuid.uuid4(), ordinal=0, text="Sin tiempos", token_count=2
    )
    assert tr.lines_of(plain) == ["Sin tiempos"]
