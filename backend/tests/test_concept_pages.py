# ruff: noqa: F811  (the rir fixture is imported and used as a parameter)
"""A concept's written page: proposed by the AI from its claims (every paragraph with
verified quotes), accepted as is or edited, written by the user, history and restore."""

from kos.ai import providers
from kos.ai.providers import ProviderResult, Usage
from kos.knowledge import pages
from kos.knowledge import pages_ai as pai

from .test_definitions import rir  # noqa: F401  (fixture)
from .test_knowledge import run_jobs
from .test_study import docs_in


class Model:
    def __init__(self):
        self.calls = []

    async def complete_structured(self, **kw):
        self.calls.append(kw)
        frags = {r: t for r, t in docs_in(kw).items() if r.startswith("f")}
        ref = next(r for r, t in frags.items() if "repeticiones que quedan" in t)
        parsed = pai.PageOut(
            sections=[
                pai.SectionOut(
                    heading="Qué es",
                    paragraphs=[
                        pai.ParagraphOut(
                            text="El RIR son las repeticiones que quedan antes del fallo.",
                            citations=[
                                pai.CitationOut(
                                    fragment=ref,
                                    quote="las repeticiones que quedan antes del fallo muscular",
                                ),
                                pai.CitationOut(fragment="f99", quote="no existe"),
                            ],
                        ),
                        pai.ParagraphOut(text="Un párrafo inventado sin cita.", citations=[]),
                    ],
                ),
                pai.SectionOut(
                    heading="## Para qué sirve",
                    paragraphs=[
                        pai.ParagraphOut(
                            text="Se usa para regular la intensidad.",
                            citations=[
                                pai.CitationOut(
                                    fragment=ref,
                                    quote="las repeticiones que quedan antes del fallo muscular",
                                )
                            ],
                        )
                    ],
                ),
            ],
            note=None,
        )
        return ProviderResult(
            parsed=parsed,
            stop_reason="end_turn",
            model_served="claude-opus-5-5",
            usage=Usage(input_tokens=3000, output_tokens=800),
            request_id="req",
        )


async def test_ai_page_is_a_cited_proposal_then_accepted_edited_and_restored(
    auth_client,
    rir,
    monkeypatch,  # noqa: F811
):
    model = Model()
    monkeypatch.setattr(providers, "get_provider", lambda: model)
    eid = rir["id"]
    first = (await auth_client.get(f"/api/entities/{eid}/page")).json()
    assert first["current"] is None and first["can_generate"] and first["claims"] == 2

    r = await auth_client.post(f"/api/entities/{eid}/page/generate")
    assert r.status_code == 202, r.text
    assert r.json()["estimate"]["fragments"] >= 1
    assert (await auth_client.post(f"/api/entities/{eid}/page/generate")).status_code == 409
    await run_jobs()
    assert len(model.calls) == 1
    # only the concept sheet and its fragments are sent (no search)
    assert set(docs_in(model.calls[0])) == {"k1", "f1"}

    data = (await auth_client.get(f"/api/entities/{eid}/page")).json()
    assert data["current"] is None
    (prop,) = data["proposals"]
    assert prop["origin"] == "ai"
    # the same quote twice is one citation; the invented one is dropped
    assert len(prop["citations"]) == 1
    assert prop["body"].startswith("## Qué es\n\nEl RIR son las repeticiones")
    assert "## Para qué sirve" in prop["body"] and "## ##" not in prop["body"]
    assert prop["body"].count("[1]") == 2
    assert "1 párrafo(s) sin ninguna cita" in prop["note"]

    # accept it edited: the invented paragraph goes
    edited = prop["body"].replace("Un párrafo inventado sin cita.\n\n", "")
    r = await auth_client.post(
        f"/api/entities/{eid}/page/{prop['id']}/accept", json={"body": edited}
    )
    assert r.status_code == 200 and r.json()["edited"] is True
    cur = (await auth_client.get(f"/api/entities/{eid}/page")).json()["current"]
    assert "inventado" not in cur["body"] and cur["status"] == "current"

    # your own edit of the current page: marks are renumbered, unknown ones refused
    bad = await auth_client.put(
        f"/api/entities/{eid}/page", json={"body": "Texto [2]", "base_id": cur["id"]}
    )
    assert bad.status_code == 400 and "[2]" in bad.json()["detail"]
    mine = await auth_client.put(
        f"/api/entities/{eid}/page",
        json={"body": "## Resumen\n\nMi versión [1].", "base_id": cur["id"]},
    )
    assert mine.status_code == 200 and mine.json()["origin"] == "user"
    data = (await auth_client.get(f"/api/entities/{eid}/page")).json()
    assert data["current"]["body"] == "## Resumen\n\nMi versión [1]."
    assert [h["id"] for h in data["history"]] == [cur["id"]]

    # bring back the earlier one
    r = await auth_client.post(f"/api/entities/{eid}/page/{cur['id']}/accept", json={})
    assert r.status_code == 200
    data = (await auth_client.get(f"/api/entities/{eid}/page")).json()
    assert data["current"]["id"] == cur["id"] and len(data["history"]) == 1


async def test_without_enough_claims_nothing_is_asked(auth_client):
    from .test_knowledge import entity

    e = await entity(auth_client, "Concepto vacío PRUEBA")
    data = (await auth_client.get(f"/api/entities/{e['id']}/page")).json()
    assert data["can_generate"] is False
    r = await auth_client.post(f"/api/entities/{e['id']}/page/generate")
    assert r.status_code == 409 and "afirmaciones" in r.json()["detail"]
    # you can still write it yourself (no citations)
    r = await auth_client.put(f"/api/entities/{e['id']}/page", json={"body": "Mis notas."})
    assert r.status_code == 200 and r.json()["citations"] == []


def test_renumber_follows_reading_order_and_drops_unused():
    cits = [{"quote": "a"}, {"quote": "b"}, {"quote": "c"}]
    body, kept = pages.renumber("Uno [3]. Dos [1] [3].", cits)
    assert body == "Uno [1]. Dos [2] [1]." and kept == [{"quote": "c"}, {"quote": "a"}]


async def test_page_needs_a_session(client):
    import uuid

    assert (await client.get(f"/api/entities/{uuid.uuid4()}/page")).status_code == 401


async def test_claude_reads_the_accepted_page_over_mcp(auth_client, rir, db):  # noqa: F811
    from kos.mcp_server import tokens

    from .test_mcp import data, mcp_client, serve

    await auth_client.put(
        f"/api/entities/{rir['id']}/page", json={"body": "## Qué es\n\nMis notas."}
    )
    _, raw = await tokens.create(db, "lectura", False)
    async with serve() as app, mcp_client(app, raw) as c:
        r = data(await c.call_tool("concept_page", {"concept": "RIR"}))
    assert r["page"] == "## Qué es\n\nMis notas." and r["origin"] == "user"
