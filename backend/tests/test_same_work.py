"""Two different files of the same article are found and can be joined."""

import uuid

from sqlalchemy import select

from kos.models import AuditLog, PdfAnnotation, Source, SourceStatus

from .test_knowledge import run_jobs

ARTICLE = "# Efectos del entrenamiento al fallo\n\ndoi: 10.1234/prueba.2024.001\n\n{}"


async def upload(client, name, text):
    r = await client.post("/api/sources", files={"file": (name, text.encode())})
    return r.json()["source"]["id"]


async def test_same_doi_on_first_page_is_found_and_joined(auth_client, db):
    a = await upload(auth_client, "PRUEBA mio.md", ARTICLE.format("Mi copia con notas."))
    b = await upload(auth_client, "PRUEBA zotero.md", ARTICLE.format("La copia de Zotero."))
    c = await upload(auth_client, "PRUEBA otro.md", "# Otro\n\nNada que ver.")
    await run_jobs()

    groups = (await auth_client.get(f"/api/sources/{a}/same-work")).json()
    assert len(groups) == 1
    assert {s["id"] for s in groups[0]["sources"]} == {a, b}
    assert "10.1234/prueba.2024.001" in groups[0]["reasons"][0]
    assert (await auth_client.get(f"/api/sources/{c}/same-work")).json() == []

    # a highlight on the copy that will be archived moves to the one kept
    hl = PdfAnnotation(
        source_id=uuid.UUID(b),
        ink_id="k1",
        type="highlight",
        page=0,
        origin="kindle",
        external_key="kindle:k1",
        text="La copia de Zotero.",
        data={},
    )
    db.add(hl)
    await db.commit()
    hl_id = hl.id
    r = await auth_client.post(f"/api/sources/{a}/join", json={"other_id": b})
    assert r.status_code == 200, r.text
    db.expire_all()
    other = await db.get(Source, uuid.UUID(b))
    assert other.status == SourceStatus.archived
    assert "Unida a" in other.notes
    assert r.json()["moved"]["highlights"] == 1
    assert (await db.get(PdfAnnotation, hl_id)).source_id == uuid.UUID(a)
    assert await db.scalar(select(AuditLog).where(AuditLog.action == "source.joined"))
    # once joined, no group remains
    assert (await auth_client.get("/api/same-work")).json() == []

    # restoring brings it back as it was
    r = await auth_client.post(f"/api/sources/{b}/restore")
    assert r.status_code == 200
    assert (
        await auth_client.post(f"/api/sources/{a}/join", json={"other_id": a})
    ).status_code == 400
