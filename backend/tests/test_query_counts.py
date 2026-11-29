"""The lists that grow with your library must not make one query per row: the cost of
loading the page stays the same with 2 studies or 40, with 2 highlights or 40."""

import contextlib
import uuid

from sqlalchemy import event, select

from kos.db import get_engine
from kos.evidence import service as ev
from kos.knowledge import service as ks
from kos.models import PdfAnnotation, Person, PublicationAuthor, SourceSegment

from .test_knowledge import entity, run_jobs


@contextlib.contextmanager
def count_queries():
    n = {"q": 0}

    def on(*_a, **_k):
        n["q"] += 1

    engine = get_engine().sync_engine
    event.listen(engine, "before_cursor_execute", on)
    try:
        yield n
    finally:
        event.remove(engine, "before_cursor_execute", on)


async def add_studies(db, count: int, start: int = 0) -> None:
    person = Person(name=f"Autora Prueba {start}")
    db.add(person)
    await db.flush()
    for i in range(start, start + count):
        pub = await ev.create(db, {"title": f"Estudio número {i}", "year": 2000 + i % 20})
        db.add(PublicationAuthor(publication_id=pub.id, person_id=person.id, position=0))
    await db.commit()


async def test_the_studies_list_costs_the_same_with_more_studies(auth_client, db):
    await add_studies(db, 2)
    await auth_client.get("/api/publications")  # warm up (session, sessions table…)
    with count_queries() as few:
        r = await auth_client.get("/api/publications")
    assert len(r.json()) == 2 and r.json()[0]["authors"]
    await add_studies(db, 38, start=2)
    with count_queries() as many:
        r = await auth_client.get("/api/publications")
    assert len(r.json()) == 40
    assert many["q"] == few["q"], (few, many)


async def test_the_highlights_of_a_source_cost_the_same_with_more_highlights(auth_client, db):
    r = await auth_client.post(
        "/api/sources",
        files={"file": ("libro.md", b"# Fuerza\n\nLa fuerza depende de la velocidad.\n")},
    )
    source = r.json()["source"]
    await run_jobs()
    seg = (await db.scalars(select(SourceSegment.id))).first()
    concept = await entity(auth_client, "Velocidad de ejecución PRUEBA")

    async def add(n: int, start: int) -> None:
        for i in range(start, start + n):
            claim = await ks.add_claim(
                db,
                text_=f"Afirmación {i}",
                claim_type="reported_fact",
                entities=[(uuid.UUID(concept["id"]), "subject")],
                evidence=[(seg, "La fuerza depende de la velocidad.")],
            )
            db.add(
                PdfAnnotation(
                    source_id=uuid.UUID(source["id"]),
                    version_id=None,
                    ink_id=f"k{i}",
                    type="highlight",
                    page=0,
                    origin="kindle",
                    external_key=f"kindle:{i}",
                    text="La fuerza depende de la velocidad.",
                    data={"id": f"k{i}", "type": "imported-highlight", "page": 0},
                    claim_id=claim.id,
                )
            )
        await db.commit()

    await add(2, 0)
    url = f"/api/sources/{source['id']}/highlights"
    await auth_client.get(url)
    with count_queries() as few:
        r = await auth_client.get(url)
    assert r.json()["total"] == 2 and r.json()["items"][0]["concept"]["slug"]
    await add(38, 2)
    with count_queries() as many:
        r = await auth_client.get(url)
    assert r.json()["total"] == 40
    assert many["q"] == few["q"], (few, many)
