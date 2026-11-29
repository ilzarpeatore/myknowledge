"""El conocimiento de una lección, de un módulo y de un curso.

Una extracción por fuente, tres niveles de agrupación. Las afirmaciones se insertan
a mano (sin modelo) porque lo que se comprueba aquí es la agrupación, no la
extracción: que un concepto citado en varias lecciones del módulo salga una sola vez,
y que el desglose por lección siga siendo accesible.
"""

import uuid

from sqlalchemy import select

import kos.ingestion.pipeline  # noqa: F401  (registers job handlers)
from kos.config import get_settings
from kos.db import get_sessionmaker
from kos.jobs import worker
from kos.knowledge import service as ks
from kos.models import (
    Claim,
    ClaimEntity,
    Entity,
    Evidence,
    Job,
    KnowledgeExtraction,
    LessonPart,
    SourceSegment,
    SourceVersion,
)

TEXT = (
    "# Pliometría\n\nEl ciclo de estiramiento-acortamiento almacena energía elástica "
    "en el tendón y la devuelve en la fase concéntrica.\n\n"
    "## Dosis\n\nUn contacto de alta intensidad exige más recuperación que diez de baja.\n"
)


async def run_jobs():
    while await worker.run_once(get_sessionmaker(), get_settings(), "test"):
        pass


async def upload(client, name, body):
    r = await client.post("/api/sources", files={"file": (name, body.encode())})
    assert r.status_code == 200, r.text
    return r.json()["source"]


async def course_with_two_lessons(client):
    c = (await client.post("/api/courses", json={"title": "Curso EXOS"})).json()
    m = (await client.post(f"/api/courses/{c['id']}/modules", json={"title": "Pliometría"})).json()
    l1 = (await client.post(f"/api/modules/{m['id']}/lessons", json={"title": "Teoría"})).json()
    l2 = (await client.post(f"/api/modules/{m['id']}/lessons", json={"title": "Práctica"})).json()
    return c, m, l1, l2


async def attach(client, course_id, lesson_id, source_id):
    r = await client.post(
        f"/api/courses/{course_id}/materials",
        json={"source_id": source_id, "lesson_id": lesson_id},
    )
    assert r.status_code in (200, 201), r.text


async def claim_about(db, source_id: str, concept: str, text: str) -> None:
    """Una afirmación sobre `concept`, citada en el primer fragmento de esa fuente."""
    seg = await db.scalar(
        select(SourceSegment)
        .join(SourceVersion, SourceVersion.id == SourceSegment.source_version_id)
        .where(SourceVersion.source_id == uuid.UUID(source_id))
        .order_by(SourceSegment.ordinal)
    )
    assert seg is not None, "la fuente no tiene fragmentos: ¿corrieron los jobs?"
    entity = await db.scalar(select(Entity).where(Entity.canonical_name == concept))
    if entity is None:
        entity = await ks.create_entity(db, type_key="concept", name=concept)
        await db.flush()
    claim = Claim(text=text, claim_type="reported_fact", review_status="accepted", origin="user")
    db.add(claim)
    await db.flush()
    quote = seg.text[:24]
    db.add(
        Evidence(
            claim_id=claim.id,
            segment_id=seg.id,
            quote=quote,
            quote_char_start=0,
            quote_char_end=len(quote),
        )
    )
    db.add(ClaimEntity(claim_id=claim.id, entity_id=entity.id))
    await db.commit()


async def test_the_module_sums_its_lessons_and_still_separates_them(auth_client, db):
    c, m, l1, l2 = await course_with_two_lessons(auth_client)
    s1 = await upload(auth_client, "teoria.md", TEXT)
    s2 = await upload(auth_client, "practica.md", TEXT.replace("Pliometría", "Saltos"))
    await attach(auth_client, c["id"], l1["id"], s1["id"])
    await attach(auth_client, c["id"], l2["id"], s2["id"])
    await run_jobs()
    # el mismo concepto en las dos lecciones, y uno propio de la segunda
    await claim_about(db, s1["id"], "Ciclo de estiramiento-acortamiento", "Almacena energía.")
    await claim_about(db, s2["id"], "Ciclo de estiramiento-acortamiento", "Se entrena con saltos.")
    await claim_about(db, s2["id"], "Dosis de contactos", "Diez contactos bajos != uno alto.")

    mod = (await auth_client.get(f"/api/modules/{m['id']}/knowledge")).json()
    assert mod["title"] == "Pliometría" and mod["course"]["title"] == "Curso EXOS"
    # el concepto compartido es UNO, con las dos lecciones en las que aparece
    shared = next(k for k in mod["concepts"] if k["claims"] == 2)
    assert shared["name"] == "Ciclo de estiramiento-acortamiento"
    assert sorted(shared["lessons"]) == sorted([l1["id"], l2["id"]])
    assert len(mod["concepts"]) == 2 and mod["claims"] == 3

    # y el desglose por lección sigue accesible desde la misma respuesta
    by_lesson = {x["id"]: x for x in mod["lessons"]}
    assert by_lesson[l1["id"]] == {"id": l1["id"], "title": "Teoría", "concepts": 1, "claims": 1}
    assert by_lesson[l2["id"]]["concepts"] == 2 and by_lesson[l2["id"]]["claims"] == 2

    # la lección sola solo trae lo suyo
    one = (await auth_client.get(f"/api/lessons/{l2['id']}/knowledge")).json()
    assert {k["name"] for k in one["concepts"]} == {
        "Ciclo de estiramiento-acortamiento",
        "Dosis de contactos",
    }
    assert one["claims"] == 2 and [x["id"] for x in one["lessons"]] == [l2["id"]]

    # y el curso entero es la misma suma
    whole = (await auth_client.get(f"/api/courses/{c['id']}/knowledge")).json()
    assert whole["claims"] == 3 and len(whole["concepts"]) == 2
    assert whole["materials"]["usd"] is None or whole["materials"]["usd"] == 0  # sin estimar


async def test_the_whole_module_is_extracted_with_one_request(auth_client, db):
    c, m, l1, l2 = await course_with_two_lessons(auth_client)
    # contenido distinto a propósito: el mismo texto sería la misma fuente (sha256)
    s1 = await upload(auth_client, "a.md", TEXT)
    s2 = await upload(auth_client, "b.md", TEXT.replace("tendón", "aponeurosis"))
    await attach(auth_client, c["id"], l1["id"], s1["id"])
    await attach(auth_client, c["id"], l2["id"], s2["id"])

    # sin texto procesado todavía: no se encola nada y lo dice
    early = (await auth_client.post(f"/api/modules/{m['id']}/knowledge-extraction")).json()
    assert early["started"] == []
    assert [x["why"] for x in early["skipped"]] == ["texto sin procesar"] * 2

    await run_jobs()
    state = (await auth_client.get(f"/api/modules/{m['id']}/knowledge")).json()["materials"]
    assert state["total"] == 2 and state["text_ready"] == 2 and state["pending"] == 2
    assert state["extracted"] == 0

    r = await auth_client.post(f"/api/modules/{m['id']}/knowledge-extraction")
    assert r.status_code == 202
    out = r.json()
    assert len(out["started"]) == 2 and out["skipped"] == []
    queued = (await db.scalars(select(Job).where(Job.kind == "source.extract_knowledge"))).all()
    assert len(queued) == 2
    # el presupuesto estimado queda anotado en el job, como en el disparo por fuente
    assert all("estimate_usd" in j.payload for j in queued)

    # idempotente: no duplica lo que ya está en curso
    again = (await auth_client.post(f"/api/modules/{m['id']}/knowledge-extraction")).json()
    assert again["started"] == []
    assert [x["why"] for x in again["skipped"]] == ["ya en curso"] * 2


async def test_an_extraction_already_finished_is_not_repeated(auth_client, db):
    c, m, l1, _l2 = await course_with_two_lessons(auth_client)
    s = await upload(auth_client, "solo.md", TEXT.replace("elástica", "elastica"))
    await attach(auth_client, c["id"], l1["id"], s["id"])
    await run_jobs()
    version = await db.scalar(
        select(SourceVersion).where(SourceVersion.source_id == uuid.UUID(s["id"]))
    )
    db.add(
        KnowledgeExtraction(
            source_version_id=version.id, status="completed", stats={}, last_ordinal=9
        )
    )
    await db.commit()
    out = (await auth_client.post(f"/api/modules/{m['id']}/knowledge-extraction")).json()
    assert out["started"] == [] and [x["why"] for x in out["skipped"]] == ["ya extraído"]
    state = (await auth_client.get(f"/api/modules/{m['id']}/knowledge")).json()["materials"]
    assert state["extracted"] == 1 and state["pending"] == 0


async def test_knowledge_of_something_that_does_not_exist_is_404(auth_client):
    missing = uuid.uuid4()
    for what in ("lessons", "modules", "courses"):
        path = f"/api/{what}/{missing}/knowledge"
        assert (await auth_client.get(path)).status_code == 404
    assert (
        await auth_client.post(f"/api/modules/{missing}/knowledge-extraction")
    ).status_code == 404


async def test_a_course_built_from_the_chapters_of_one_document_is_not_empty(auth_client, db):
    """Regresion: el curso INK tiene UN documento colgado del curso y sus lecciones
    salen de sus capitulos (`lesson_parts`), no de materiales por leccion. Mirando solo
    `course_materials` el modulo salia con 0 conceptos y 0/0 materiales, y el boton de
    redactar la pagina quedaba deshabilitado."""
    c, m, l1, l2 = await course_with_two_lessons(auth_client)
    s = await upload(auth_client, "apuntes.md", TEXT)
    # colgado del CURSO, no de una leccion
    r = await auth_client.post(
        f"/api/courses/{c['id']}/materials", json={"source_id": s["id"], "lesson_id": None}
    )
    assert r.status_code in (200, 201), r.text
    await run_jobs()
    version = await db.scalar(
        select(SourceVersion).where(SourceVersion.source_id == uuid.UUID(s["id"]))
    )
    for lesson in (l1, l2):  # cada leccion lee un trozo de ese documento
        db.add(
            LessonPart(
                lesson_id=uuid.UUID(lesson["id"]),
                position=0,
                source_version_id=version.id,
                kind="slides",
            )
        )
    await db.commit()
    await claim_about(db, s["id"], "Ciclo de estiramiento-acortamiento", "Almacena energia.")

    mod = (await auth_client.get(f"/api/modules/{m['id']}/knowledge")).json()
    # UNA afirmacion en el modulo, aunque las dos lecciones lean ese mismo fragmento:
    # se cuentan afirmaciones distintas, no una suma por leccion
    assert mod["claims"] == 1 and len(mod["concepts"]) == 1
    assert sorted(mod["concepts"][0]["lessons"]) == sorted([l1["id"], l2["id"]])
    por_leccion = {x["id"]: x for x in mod["lessons"]}
    assert por_leccion[l1["id"]]["claims"] == 1 and por_leccion[l2["id"]]["claims"] == 1
    # y el material del que salen los capitulos esta en la lista, para poder extraerlo
    assert mod["materials"]["total"] == 1
    assert mod["materials"]["items"][0]["title"] == s["title"]

    one = (await auth_client.get(f"/api/lessons/{l1['id']}/knowledge")).json()
    assert one["claims"] == 1 and one["materials"]["total"] == 1

    # y el disparo en bloque lo encola, que antes no encontraba nada
    out = (await auth_client.post(f"/api/modules/{m['id']}/knowledge-extraction")).json()
    assert len(out["started"]) == 1
