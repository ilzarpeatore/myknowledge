"""Reprocessing a source that knowledge cites: no citation is lost.

The original file is the same, but its extraction changes (a better extractor, OCR).
Here the change is simulated by swapping the text the extractor returns. Every citation
must follow its text to the new fragments; one whose text is gone keeps its old
fragment, marked as «texto anterior», and is never deleted.
"""

import uuid

from sqlalchemy import select

from kos.ingestion import pipeline
from kos.ingestion.extract import Extracted, Unit
from kos.knowledge import service as ks
from kos.models import (
    Claim,
    EntityDefinition,
    Evidence,
    Flashcard,
    SourceSegment,
    SourceVersion,
)
from kos.study import cards

from .test_knowledge import entity, run_jobs

BEFORE = (
    "# Fatiga\n\nLa fatiga periférica reduce la producción de fuerza del músculo.\n\n"
    "## Recuperación\n\nLa recuperación completa puede llevar entre 48 y 72 horas.\n\n"
    "## Nota\n\nEste párrafo desaparecerá en la nueva extracción."
)
# A new extraction: an introduction first (every fragment moves), the same sentences
# with different spacing, and one paragraph gone.
AFTER = (
    "# Introducción\n\nUn párrafo nuevo que la extracción anterior no veía.\n\n"
    "# Fatiga\n\nLa  fatiga periférica reduce la producción\nde fuerza del músculo.\n\n"
    "## Recuperación\n\nLa recuperación completa puede llevar entre 48 y 72 horas."
)


def fake_extract(text: str):
    def run(path, mime):
        return Extracted(
            units=[Unit(page_no=None, text=text)],
            page_count=None,
            extractor="text",
            extractor_version="test",
            markdown=True,
        )

    return run


async def setup(auth_client, db, monkeypatch):
    monkeypatch.setattr(pipeline, "extract", fake_extract(BEFORE))
    r = await auth_client.post("/api/sources", files={"file": ("apuntes.md", b"# x\n\ny\n")})
    src = r.json()["source"]
    await run_jobs()
    version = await db.scalar(
        select(SourceVersion).where(SourceVersion.source_id == uuid.UUID(src["id"]))
    )
    vid = version.id
    segs = (
        await db.scalars(
            select(SourceSegment)
            .where(SourceSegment.source_version_id == vid)
            .order_by(SourceSegment.ordinal)
        )
    ).all()
    return src, vid, {s.text.split("\n")[-1][:20]: s for s in segs}


async def test_citations_follow_their_text_when_a_cited_source_is_reprocessed(
    auth_client, db, monkeypatch
):
    src, vid, segs = await setup(auth_client, db, monkeypatch)
    fatiga = next(s for k, s in segs.items() if k.startswith("La fatiga"))
    recup = next(s for k, s in segs.items() if k.startswith("La recuperación"))
    nota = next(s for k, s in segs.items() if k.startswith("Este párrafo"))
    fatiga_id, nota_id = fatiga.id, nota.id
    e = await entity(auth_client, "Fatiga periférica PRUEBA")
    eid = uuid.UUID(e["id"])
    c1 = await ks.add_claim(
        db,
        text_="La fatiga periférica reduce la fuerza",
        claim_type="reported_fact",
        entities=[(eid, "subject")],
        evidence=[(fatiga.id, "La fatiga periférica reduce la producción de fuerza")],
    )
    c2 = await ks.add_claim(
        db,
        text_="Se recupera en 48-72 h",
        claim_type="reported_fact",
        entities=[(eid, "subject")],
        evidence=[(recup.id, "entre 48 y 72 horas")],
    )
    c3 = await ks.add_claim(
        db,
        text_="Una nota que va a desaparecer",
        claim_type="reported_fact",
        entities=[(eid, "subject")],
        evidence=[(nota.id, "Este párrafo desaparecerá")],
    )
    card = cards.add_card(
        db,
        entity_id=eid,
        front="¿Cuánto tarda la recuperación?",
        back="48-72 h",
        kind="qa",
        origin="user",
        segment_id=recup.id,
        quote="entre 48 y 72 horas",
    )
    await db.flush()
    card_id = card.id
    db.add(
        EntityDefinition(
            entity_id=eid,
            short="Pérdida de fuerza del músculo.",
            origin="ai",
            status="proposed",
            citations=[{"segment_id": str(fatiga.id), "quote": "La fatiga periférica"}],
        )
    )
    await db.commit()
    c1_id, c2_id, c3_id = c1.id, c2.id, c3.id

    # reprocessing is no longer refused
    monkeypatch.setattr(pipeline, "extract", fake_extract(AFTER))
    r = await auth_client.post(f"/api/sources/{src['id']}/reprocess")
    assert r.status_code == 202, r.text
    await run_jobs()

    db.expire_all()
    new = (
        await db.scalars(
            select(SourceSegment)
            .where(SourceSegment.source_version_id == vid)
            .order_by(SourceSegment.ordinal)
        )
    ).all()
    current = [s for s in new if s.superseded_at is None]
    old_kept = [s for s in new if s.superseded_at is not None]
    assert [s.ordinal for s in new] == list(range(len(new)))
    assert any("Introducción" in s.text for s in current)

    # 1. the quote moved to the new fragment, with offsets that point at it exactly
    ev1 = await db.scalar(select(Evidence).where(Evidence.claim_id == c1_id))
    seg1 = await db.get(SourceSegment, ev1.segment_id)
    assert seg1.superseded_at is None and seg1.id != fatiga_id
    assert seg1.text[ev1.quote_char_start : ev1.quote_char_end] == ev1.quote
    assert ev1.quote.split() == "La fatiga periférica reduce la producción de fuerza".split()
    ev2 = await db.scalar(select(Evidence).where(Evidence.claim_id == c2_id))
    assert (await db.get(SourceSegment, ev2.segment_id)).superseded_at is None

    # 2. the card and the AI definition followed too
    card_row = await db.get(Flashcard, card_id)
    assert card_row.segment_id == ev2.segment_id
    d = await db.scalar(select(EntityDefinition).where(EntityDefinition.entity_id == eid))
    assert d.citations[0]["segment_id"] == str(seg1.id)

    # 3. the paragraph that is gone: its claim keeps its exact quote on the old text
    ev3 = await db.scalar(select(Evidence).where(Evidence.claim_id == c3_id))
    seg3 = await db.get(SourceSegment, ev3.segment_id)
    assert seg3.id == nota_id and seg3.superseded_at is not None
    assert old_kept == [seg3]
    assert await db.get(Claim, c3_id) is not None  # nothing was deleted

    # 4. the reader shows the old text marked, search no longer finds it
    out = (await auth_client.get(f"/api/sources/{src['id']}/versions/{vid}/read")).json()
    assert [i["superseded"] for i in out["items"]][-1] is True
    hits = (await auth_client.get("/api/search?q=desaparecerá&mode=keyword")).json()
    assert not any(h["segment_id"] == str(nota_id) for h in hits)

    # 5. the extraction records what happened
    version = await db.get(SourceVersion, vid)
    stats = version.extraction_info["reprocess"]
    assert stats["kept_old"] == 1 and stats["citations_not_found"] == 1
    assert stats["reanchored"] >= 4


async def test_reprocessing_without_citations_simply_replaces(auth_client, db, monkeypatch):
    src, vid, _segs = await setup(auth_client, db, monkeypatch)
    monkeypatch.setattr(pipeline, "extract", fake_extract(AFTER))
    await auth_client.post(f"/api/sources/{src['id']}/reprocess")
    await run_jobs()
    db.expire_all()
    segs = (
        await db.scalars(select(SourceSegment).where(SourceSegment.source_version_id == vid))
    ).all()
    assert all(s.superseded_at is None for s in segs)
    version = await db.get(SourceVersion, vid)
    assert "reprocess" not in (version.extraction_info or {})
