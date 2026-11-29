"""La página redactada de un módulo: la propone la IA desde las afirmaciones de sus
lecciones (cada párrafo con su cita verificada), la aceptas tal cual o editada, la
escribes tú, y las versiones anteriores se pueden recuperar.

Lo que se comprueba aquí y no en la página del concepto: que el ámbito es el módulo
(solo sus materiales, no los del resto del curso) y que sin conocimiento extraído no se
pide nada.
"""

import uuid

from sqlalchemy import select

import kos.study.module_pages_ai  # noqa: F401  (registers the module.page handler)
from kos.ai import providers
from kos.ai.providers import ProviderResult, Usage
from kos.knowledge import pages_ai as pai
from kos.study import module_pages as mp

from .test_course_knowledge import TEXT, attach, claim_about, course_with_two_lessons, upload
from .test_knowledge import run_jobs
from .test_study import docs_in

QUOTE = "almacena energía elástica"


class Model:
    """Devuelve dos párrafos: uno citando un fragmento real y otro sin cita."""

    def __init__(self):
        self.calls = []

    async def complete_structured(self, **kw):
        self.calls.append(kw)
        frags = {r: t for r, t in docs_in(kw).items() if r.startswith("f")}
        ref = next(r for r, t in frags.items() if QUOTE in t)
        parsed = pai.PageOut(
            sections=[
                pai.SectionOut(
                    heading="De qué trata",
                    paragraphs=[
                        pai.ParagraphOut(
                            text="El módulo parte del ciclo de estiramiento-acortamiento.",
                            citations=[
                                pai.CitationOut(fragment=ref, quote=QUOTE),
                                pai.CitationOut(fragment="f99", quote="no existe"),
                            ],
                        ),
                        pai.ParagraphOut(text="Un párrafo inventado sin cita.", citations=[]),
                    ],
                )
            ],
            note=None,
        )
        return ProviderResult(
            parsed=parsed,
            stop_reason="end_turn",
            model_served="claude-sonnet-5-5",
            usage=Usage(input_tokens=4000, output_tokens=900),
            request_id="req",
        )


async def with_claims(client, db, how_many: int):
    """Un módulo con `how_many` afirmaciones citadas en sus dos lecciones."""
    c, m, l1, l2 = await course_with_two_lessons(client)
    s1 = await upload(client, "teoria.md", TEXT)
    s2 = await upload(client, "practica.md", TEXT.replace("tendón", "aponeurosis"))
    await attach(client, c["id"], l1["id"], s1["id"])
    await attach(client, c["id"], l2["id"], s2["id"])
    await run_jobs()
    for i in range(how_many):
        src = s1 if i % 2 == 0 else s2
        await claim_about(db, src["id"], f"Concepto {i}", f"Afirmación número {i}.")
    return c, m, l1, l2


async def test_the_page_of_a_module_is_written_from_its_lessons_claims(
    auth_client, db, monkeypatch
):
    model = Model()
    monkeypatch.setattr(providers, "get_provider", lambda: model)
    _c, m, _l1, _l2 = await with_claims(auth_client, db, mp.MIN_CLAIMS)
    mid = m["id"]

    first = (await auth_client.get(f"/api/modules/{mid}/page")).json()
    assert first["current"] is None and first["can_generate"] is True
    assert first["claims"] == mp.MIN_CLAIMS

    r = await auth_client.post(f"/api/modules/{mid}/page/generate")
    assert r.status_code == 202, r.text
    assert r.json()["estimate"]["fragments"] >= 1
    # no se pide dos veces a la vez
    assert (await auth_client.post(f"/api/modules/{mid}/page/generate")).status_code == 409
    await run_jobs()
    assert len(model.calls) == 1
    # solo la ficha del módulo y sus fragmentos: ninguna búsqueda
    refs = set(docs_in(model.calls[0]))
    assert "k1" in refs and all(r == "k1" or r.startswith("f") for r in refs)
    sheet = docs_in(model.calls[0])["k1"]
    assert "Módulo: Pliometría" in sheet and "Lecciones, en orden: Teoría, Práctica" in sheet

    data = (await auth_client.get(f"/api/modules/{mid}/page")).json()
    assert data["current"] is None
    (prop,) = data["proposals"]
    assert prop["origin"] == "ai" and prop["claims"] == mp.MIN_CLAIMS
    assert len(prop["citations"]) == 1  # la inventada se cae
    assert prop["body"].startswith("## De qué trata\n\nEl módulo parte")
    assert "1 párrafo(s) sin ninguna cita" in prop["note"]

    # aceptarla editada: fuera el párrafo inventado. Va al final de su apartado, así que
    # lo precede el salto doble en vez de seguirlo.
    edited = prop["body"].replace("\n\nUn párrafo inventado sin cita.", "")
    assert "inventado" not in edited
    r = await auth_client.post(
        f"/api/modules/{mid}/page/{prop['id']}/accept", json={"body": edited}
    )
    assert r.status_code == 200 and r.json()["edited"] is True
    cur = (await auth_client.get(f"/api/modules/{mid}/page")).json()["current"]
    assert "inventado" not in cur["body"] and cur["status"] == "current"

    # tu propia versión: las marcas se renumeran y una que no existe se rechaza
    bad = await auth_client.put(
        f"/api/modules/{mid}/page", json={"body": "Texto [2]", "base_id": cur["id"]}
    )
    assert bad.status_code == 400 and "[2]" in bad.json()["detail"]
    mine = await auth_client.put(
        f"/api/modules/{mid}/page",
        json={"body": "## Resumen\n\nMi versión [1].", "base_id": cur["id"]},
    )
    assert mine.status_code == 200 and mine.json()["origin"] == "user"
    data = (await auth_client.get(f"/api/modules/{mid}/page")).json()
    assert data["current"]["body"] == "## Resumen\n\nMi versión [1]."
    assert [h["id"] for h in data["history"]] == [cur["id"]]

    # recuperar la anterior
    assert (
        await auth_client.post(f"/api/modules/{mid}/page/{cur['id']}/accept", json={})
    ).status_code == 200
    data = (await auth_client.get(f"/api/modules/{mid}/page")).json()
    assert data["current"]["id"] == cur["id"]


async def test_the_page_only_sees_its_own_module(auth_client, db, monkeypatch):
    """Las afirmaciones de otro módulo del mismo curso no entran en la ficha."""
    model = Model()
    monkeypatch.setattr(providers, "get_provider", lambda: model)
    c, m, l1, _l2 = await with_claims(auth_client, db, mp.MIN_CLAIMS)
    other = (
        await auth_client.post(f"/api/courses/{c['id']}/modules", json={"title": "Otro módulo"})
    ).json()
    ol = (
        await auth_client.post(f"/api/modules/{other['id']}/lessons", json={"title": "Suya"})
    ).json()
    os_ = await upload(auth_client, "otro.md", TEXT.replace("Pliometría", "Nada que ver"))
    await attach(auth_client, c["id"], ol["id"], os_["id"])
    await run_jobs()
    await claim_about(db, os_["id"], "Concepto ajeno", "No es de este módulo.")

    assert (await auth_client.get(f"/api/modules/{other['id']}/page")).json()["claims"] == 1
    await auth_client.post(f"/api/modules/{m['id']}/page/generate")
    await run_jobs()
    sheet = docs_in(model.calls[0])["k1"]
    assert "Concepto ajeno" not in sheet
    assert str(l1["id"]) not in sheet  # la ficha lleva títulos, no identificadores


async def test_without_extracted_knowledge_nothing_is_asked(auth_client, db):
    _c, m, _l1, _l2 = await with_claims(auth_client, db, mp.MIN_CLAIMS - 1)
    data = (await auth_client.get(f"/api/modules/{m['id']}/page")).json()
    assert data["can_generate"] is False and data["min_claims"] == mp.MIN_CLAIMS
    r = await auth_client.post(f"/api/modules/{m['id']}/page/generate")
    assert r.status_code == 409 and "afirmaciones" in r.json()["detail"]
    # escribirla a mano sigue siendo posible, sin citas
    r = await auth_client.put(f"/api/modules/{m['id']}/page", json={"body": "Mis notas."})
    assert r.status_code == 200 and r.json()["citations"] == []


async def test_a_page_of_a_module_that_does_not_exist_is_404(auth_client):
    missing = uuid.uuid4()
    assert (await auth_client.get(f"/api/modules/{missing}/page")).status_code == 404
    assert (await auth_client.post(f"/api/modules/{missing}/page/generate")).status_code == 404


async def test_the_module_page_needs_a_session(client):
    assert (await client.get(f"/api/modules/{uuid.uuid4()}/page")).status_code == 401


async def test_a_module_built_from_chapters_can_have_its_page_written(auth_client, db):
    """Regresion: `live_claim_ids` contaba materiales por leccion, asi que un curso
    hecho desde los capitulos de UN documento colgado del curso daba 0 afirmaciones y
    el boton de redactar quedaba deshabilitado, con el conocimiento ya extraido."""
    from kos.models import LessonPart, SourceVersion

    c, m, l1, l2 = await course_with_two_lessons(auth_client)
    s = await upload(auth_client, "apuntes.md", TEXT)
    r = await auth_client.post(
        f"/api/courses/{c['id']}/materials", json={"source_id": s["id"], "lesson_id": None}
    )
    assert r.status_code in (200, 201), r.text
    await run_jobs()
    version = await db.scalar(
        select(SourceVersion).where(SourceVersion.source_id == uuid.UUID(s["id"]))
    )
    for lesson in (l1, l2):
        db.add(
            LessonPart(
                lesson_id=uuid.UUID(lesson["id"]),
                position=0,
                source_version_id=version.id,
                kind="slides",
            )
        )
    await db.commit()
    for i in range(mp.MIN_CLAIMS):
        await claim_about(db, s["id"], f"Concepto cap {i}", f"Afirmacion {i}.")

    data = (await auth_client.get(f"/api/modules/{m['id']}/page")).json()
    assert data["claims"] == mp.MIN_CLAIMS and data["can_generate"] is True
