# ruff: noqa: E501  (a real Readwise CSV export line)
"""Importing the highlights of an e-reader: Kindle («My Clippings.txt») and Readwise.

What is checked: reading both formats (Spanish and English Kindle, CSV and JSON),
the note that belongs to a highlight, matching each book to a source of the library,
that importing twice adds nothing, and that the highlights show up on the source's
page and in «Subrayados».
"""

import json

from kos.library.highlight_import import parse_file

from .test_knowledge import run_jobs

CLIPPINGS = """﻿Fundamentos del entrenamiento de la fuerza (González Badillo, Juan José)
- La subrayado en la página 196 | posición 2985-2986 | Añadido el lunes, 6 de enero de 2020 20:49:08

La fuerza aplicada depende de la velocidad a la que se desplaza la carga.
==========
Fundamentos del entrenamiento de la fuerza (González Badillo, Juan José)
- La nota en la página 196 | posición 2985-2986 | Añadido el lunes, 6 de enero de 2020 20:50:00

Comparar con la escala RIR.
==========
Fundamentos del entrenamiento de la fuerza (González Badillo, Juan José)
- El marcador en la página 12 | posición 100 | Añadido el lunes, 6 de enero de 2020 20:51:00

==========
Science and Practice of Strength Training (Zatsiorsky, Vladimir)
- Your Highlight on page 42 | Location 601-603 | Added on Sunday, January 5, 2020 11:20:14 PM

Strength is a motor ability, not only a muscular property.
==========
"""

READWISE_CSV = """Highlight,Book Title,Book Author,Amazon Book ID,Note,Color,Tags,Location Type,Location,Highlighted at
"La velocidad de ejecución determina el efecto del entrenamiento.","Fundamentos del entrenamiento de la fuerza","González Badillo, Juan José",B01,"ver capítulo 4",yellow,,location,3012,2021-03-04T10:00:00Z
"Periodization is the planned variation of training.","Science and Practice of Strength Training","Zatsiorsky, Vladimir",B02,,blue,,location,700,2021-03-05T11:30:00Z
"""

READWISE_JSON = json.dumps(
    [
        {
            "title": "Fundamentos del entrenamiento de la fuerza",
            "author": "González Badillo, Juan José",
            "highlights": [
                {
                    "text": "El carácter del esfuerzo es la clave de la programación.",
                    "note": "muy importante",
                    "location": 3100,
                    "highlighted_at": "2021-04-01T09:00:00Z",
                }
            ],
        }
    ]
)


def test_kindle_file_is_read_with_pages_locations_dates_and_notes():
    fmt, clippings = parse_file(CLIPPINGS.encode(), "My Clippings.txt")
    assert fmt == "kindle"
    assert len(clippings) == 2  # the bookmark is skipped, the note joins its highlight
    first = clippings[0]
    assert first.book_title == "Fundamentos del entrenamiento de la fuerza"
    assert first.book_author == "González Badillo, Juan José"
    assert first.text.startswith("La fuerza aplicada depende")
    assert first.page == 196 and "posición 2985-2986" in first.location
    assert first.note == "Comparar con la escala RIR."
    assert first.highlighted_at.year == 2020 and first.highlighted_at.month == 1
    second = clippings[1]
    assert second.page == 42 and second.highlighted_at.hour == 23  # 11:20 PM
    assert first.key != second.key


def test_readwise_csv_and_json_are_read():
    fmt, csv_items = parse_file(READWISE_CSV.encode(), "readwise.csv")
    assert fmt == "readwise" and len(csv_items) == 2
    assert csv_items[0].note == "ver capítulo 4"
    assert csv_items[0].location == "posición 3012"
    assert csv_items[0].highlighted_at.year == 2021
    fmt, json_items = parse_file(READWISE_JSON.encode(), "readwise.json")
    assert fmt == "readwise" and len(json_items) == 1
    assert json_items[0].book_title.startswith("Fundamentos")
    assert json_items[0].note == "muy importante"


async def upload_book(client, title: str, author: str = "") -> str:
    r = await client.post(
        "/api/sources",
        files={"file": (f"{title}.md", f"# {title}\n\nTexto del libro.\n".encode())},
        data={"title": title, "section": "libros"},
    )
    assert r.status_code == 200, r.text
    source = r.json()["source"]
    if author:
        await client.patch(f"/api/sources/{source['id']}", json={"authors_text": author})
    return source["id"]


async def post_highlights(client, data: bytes, filename: str, **form):
    r = await client.post(
        "/api/imports/highlights",
        files={"file": (filename, data)},
        data={k: str(v).lower() if isinstance(v, bool) else str(v) for k, v in form.items()}
        or None,
    )
    assert r.status_code == 200, r.text
    return r.json()


async def test_books_are_matched_to_sources_and_the_rest_reported(auth_client):
    sid = await upload_book(auth_client, "Fundamentos del entrenamiento de la fuerza")
    await run_jobs()
    preview = await post_highlights(auth_client, CLIPPINGS.encode(), "My Clippings.txt")
    assert preview["books"] == 2 and preview["matched_books"] == 1
    matched = next(b for b in preview["items"] if b["source_id"])
    assert matched["source_id"] == sid and matched["imported"] == 1
    unmatched = next(b for b in preview["items"] if not b["source_id"])
    assert unmatched["title"].startswith("Science and Practice")
    # nothing was written yet
    assert (await auth_client.get("/api/annotations")).json()["total"] == 0

    out = await post_highlights(auth_client, CLIPPINGS.encode(), "My Clippings.txt", dry_run=False)
    assert out["imported"] == 1 and out["unmatched_books"] == 1
    listing = (await auth_client.get("/api/annotations")).json()
    assert listing["total"] == 1
    item = listing["items"][0]
    assert item["origin"] == "kindle" and item["source_id"] == sid
    assert item["text"].startswith("La fuerza aplicada")
    assert item["comment"] == "Comparar con la escala RIR."
    assert "posición 2985-2986" in item["location"]

    # they show up on the source's page too
    on_source = (await auth_client.get(f"/api/sources/{sid}/highlights")).json()
    assert on_source["total"] == 1 and on_source["items"][0]["origin"] == "kindle"


async def test_importing_twice_adds_nothing(auth_client):
    await upload_book(auth_client, "Fundamentos del entrenamiento de la fuerza")
    await post_highlights(auth_client, CLIPPINGS.encode(), "My Clippings.txt", dry_run=False)
    again = await post_highlights(
        auth_client, CLIPPINGS.encode(), "My Clippings.txt", dry_run=False
    )
    assert again["imported"] == 0 and again["already"] == 1
    assert (await auth_client.get("/api/annotations")).json()["total"] == 1


async def test_a_chosen_source_takes_every_highlight(auth_client):
    sid = await upload_book(auth_client, "Mis apuntes")
    out = await post_highlights(
        auth_client, READWISE_CSV.encode(), "readwise.csv", dry_run=False, source_id=sid
    )
    assert out["imported"] == 2 and out["format"] == "readwise"
    listing = (await auth_client.get(f"/api/annotations?source_id={sid}")).json()
    assert listing["total"] == 2
    assert {i["origin"] for i in listing["items"]} == {"readwise"}


async def test_books_without_a_source_can_be_created_as_one(auth_client):
    out = await post_highlights(
        auth_client,
        READWISE_JSON.encode(),
        "readwise.json",
        dry_run=False,
        create_missing=True,
    )
    assert out["imported"] == 1
    book = out["items"][0]
    assert book["created_source"] is True
    source = (await auth_client.get(f"/api/sources/{book['source_id']}")).json()
    assert source["title"] == "Fundamentos del entrenamiento de la fuerza"
    assert source["versions"] == [] and "libros" in source["sections"]


async def test_a_file_that_is_not_an_export_is_refused(auth_client):
    r = await auth_client.post(
        "/api/imports/highlights", files={"file": ("x.txt", b"una linea cualquiera")}
    )
    assert r.status_code == 400


async def test_importing_highlights_needs_a_session(client):
    r = await client.post(
        "/api/imports/highlights", files={"file": ("My Clippings.txt", CLIPPINGS.encode())}
    )
    assert r.status_code == 401


async def test_an_imported_highlight_becomes_a_claim_with_its_citation(auth_client):
    """The book is in the library too: the quote is found in its fragments, so the
    highlight can be cited like any other passage."""
    text = (
        "# Fuerza\n\nLa fuerza aplicada depende de la velocidad a la que se desplaza"
        " la carga, y esa relación define el carácter del esfuerzo.\n"
    )
    r = await auth_client.post(
        "/api/sources",
        files={"file": ("libro.md", text.encode())},
        data={"title": "Fundamentos del entrenamiento de la fuerza", "section": "libros"},
    )
    assert r.status_code == 200
    await run_jobs()
    await post_highlights(auth_client, CLIPPINGS.encode(), "My Clippings.txt", dry_run=False)
    item = (await auth_client.get("/api/annotations")).json()["items"][0]
    assert item["origin"] == "kindle"

    r = await auth_client.post(
        f"/api/highlights/{item['annotation_id']}/claim",
        json={"entity": {"name": "Carácter del esfuerzo"}, "claim_type": "reported_fact"},
    )
    assert r.status_code == 201, r.text
    concept = (await auth_client.get(f"/api/entities/{r.json()['concept']['slug']}")).json()
    claim = concept["claims"][0]
    assert claim["evidence"][0]["quote"].startswith("La fuerza aplicada depende")
    # and the highlight remembers what it became
    assert (await auth_client.get("/api/annotations")).json()["items"][0]["claim_id"]


async def test_a_highlight_not_found_as_is_can_be_tied_to_a_fragment_by_hand(auth_client):
    """A different edition or OCR errors: the Kindle text is not in the PDF as is.
    The user picks the fragment and the sentence, and then it can be cited."""
    text = (
        "# Fuerza\n\nLo que importa es que la fuerza que se aplica depende de la velocidad con"
        " que se mueve la carga. Esa relación define el carácter del esfuerzo.\n"
    )
    r = await auth_client.post(
        "/api/sources",
        files={"file": ("libro.md", text.encode())},
        data={"title": "Fundamentos del entrenamiento de la fuerza", "section": "libros"},
    )
    assert r.status_code == 200
    await run_jobs()
    await post_highlights(auth_client, CLIPPINGS.encode(), "My Clippings.txt", dry_run=False)
    item = (await auth_client.get("/api/annotations")).json()["items"][0]
    aid = item["annotation_id"]

    # the Kindle wording («a la que se desplaza») is not in this edition
    r = await auth_client.post(
        f"/api/highlights/{aid}/claim", json={"entity": {"name": "Velocidad PRUEBA"}}
    )
    assert r.status_code == 409

    cands = (await auth_client.get(f"/api/highlights/{aid}/candidates")).json()["candidates"]
    assert cands and "depende de la velocidad" in cands[0]["suggested_quote"]
    bad = await auth_client.post(
        f"/api/highlights/{aid}/anchor",
        json={"segment_id": cands[0]["segment_id"], "quote": "una frase que no está"},
    )
    assert bad.status_code == 400
    ok = await auth_client.post(
        f"/api/highlights/{aid}/anchor",
        json={"segment_id": cands[0]["segment_id"], "quote": cands[0]["suggested_quote"]},
    )
    assert ok.status_code == 200, ok.text

    r = await auth_client.post(
        f"/api/highlights/{aid}/claim", json={"entity": {"name": "Velocidad PRUEBA"}}
    )
    assert r.status_code == 201, r.text
    concept = (await auth_client.get(f"/api/entities/{r.json()['concept']['slug']}")).json()
    assert "depende de la velocidad" in concept["claims"][0]["evidence"][0]["quote"]
