# ruff: noqa: E501  (real bibliography records read better on one line)
"""Importing a bibliography from a reference manager (Zotero, Mendeley, EndNote).

What is checked: reading BibTeX and RIS (accents, braces, several authors, DOI,
attachments), the studies that are created, the authors that become people of the
Autores library, the PDF that arrives linked to its study, the references already
found in the documents that get linked, and that importing twice changes nothing.
"""

import io
import zipfile

import pytest

from kos.references.bibfile import BibParseError, parse, parse_bibtex, parse_ris
from kos.references.bibimport import entry_reference_keys

from .pdfgen import make_pdf
from .test_knowledge import run_jobs

BIB = r"""
@article{schoenfeld2017dose,
  title = {Dose-response relationship between weekly resistance training volume and increases in muscle mass},
  author = {Schoenfeld, Brad J. and Ogborn, Dan and Krieger, James W.},
  journal = {Journal of Sports Sciences},
  year = {2017},
  volume = {35},
  doi = {10.1080/02640414.2016.1210197},
  abstract = {A systematic review and meta-analysis.},
  file = {Full Text PDF:files/12/Schoenfeld et al. - 2017.pdf:application/pdf},
}

@book{gonzalez2002fundamentos,
  title = {Fundamentos del entrenamiento de la {Fuerza}},
  author = {Gonz{\'a}lez Badillo, Juan Jos{\'e} and Gorost{\i}aga, Esteban},
  publisher = {Inde},
  year = {2002},
}

@misc{sinnada,
  note = {sin título ni autores}
}
"""

RIS = """TY  - JOUR
AU  - Helms, Eric R.
AU  - Cronin, Jim
TI  - Application of the repetitions in reserve-based rating of perceived exertion scale
JO  - Strength and Conditioning Journal
PY  - 2016
DO  - https://doi.org/10.1519/SSC.0000000000000218
AB  - A practical application.
KW  - RIR
KW  - RPE
L1  - files/30/Helms 2016.pdf
ER  -

TY  - BOOK
AU  - Zatsiorsky, Vladimir M.
TI  - Science and Practice of Strength Training
PY  - 2006
PB  - Human Kinetics
ER  -
"""


def test_bibtex_reads_authors_accents_doi_and_attachments():
    entries = parse_bibtex(BIB)
    assert [e.entry_type for e in entries] == ["article", "book", "other"]
    first = entries[0]
    assert first.title.startswith("Dose-response relationship")
    assert first.authors == ["Schoenfeld, Brad J.", "Ogborn, Dan", "Krieger, James W."]
    assert (first.year, first.doi) == (2017, "10.1080/02640414.2016.1210197")
    assert first.journal == "Journal of Sports Sciences"
    assert first.files == ["files/12/Schoenfeld et al. - 2017.pdf"]
    book = entries[1]
    assert book.title == "Fundamentos del entrenamiento de la Fuerza"  # braces dropped
    assert book.authors == ["González Badillo, Juan José", "Gorostiaga, Esteban"]
    assert book.publisher == "Inde"
    # a record without title or authors still gets a usable label (its citation key)
    assert entries[2].title == "sinnada"


def test_ris_reads_records_dois_and_files():
    entries = parse_ris(RIS)
    assert len(entries) == 2
    helms, zats = entries
    assert helms.authors == ["Helms, Eric R.", "Cronin, Jim"]
    assert (helms.year, helms.doi) == (2016, "10.1519/ssc.0000000000000218")
    assert helms.journal == "Strength and Conditioning Journal"
    assert helms.keywords == ["RIR", "RPE"]
    assert helms.files == ["files/30/Helms 2016.pdf"]
    assert (zats.entry_type, zats.publisher) == ("book", "Human Kinetics")


def test_format_is_read_from_the_content_not_the_extension():
    assert parse(RIS.encode(), "export.bib")[0] == "ris"
    assert parse(BIB.encode(), "export.ris")[0] == "bibtex"
    with pytest.raises(BibParseError):
        parse(b"hola, esto no es una bibliografia", "x.bib")


def test_reference_keys_match_the_scanner():
    entry = parse_bibtex(BIB)[0]
    assert entry_reference_keys(entry)[:2] == ["schoenfeld 2017", "schoenfeld 2017a"]
    book = parse_bibtex(BIB)[1]
    # a compound surname: the scanner may have seen either half
    keys = entry_reference_keys(book)
    assert "gonzalez 2002" in keys and "badillo 2002" in keys


def zip_with(bib: str, files: dict[str, bytes], name: str = "Mi colección.bib") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, bib)
        for path, data in files.items():
            z.writestr(path, data)
    return buf.getvalue()


async def post_bib(client, data: bytes, filename: str, **form):
    r = await client.post(
        "/api/imports/bibliography",
        files={"file": (filename, data)},
        data={k: str(v).lower() for k, v in form.items()} or None,
    )
    assert r.status_code == 200, r.text
    return r.json()


async def test_dry_run_says_what_it_would_do_and_writes_nothing(auth_client):
    out = await post_bib(auth_client, BIB.encode(), "x.bib")
    assert out["dry_run"] is True and out["format"] == "bibtex"
    assert out["entries"] == 3 and out["new_studies"] == 3
    assert "Schoenfeld, Brad J." in out["new_authors"]
    assert (await auth_client.get("/api/publications")).json() == []


async def test_import_creates_studies_authors_and_links_references(auth_client):
    # a document that cites Schoenfeld 2017 and González Badillo 2002
    slides = (
        "# Volumen\n\nEntrenar más series no siempre es mejor (Schoenfeld et al., 2017).\n"
        "González Badillo (2002) lo explica.\n"
    )
    r = await auth_client.post("/api/sources", files={"file": ("curso.md", slides.encode())})
    assert r.status_code == 200
    await run_jobs()
    refs = (await auth_client.get("/api/references")).json()
    # in the text the scanner only sees «Badillo» of the compound surname
    assert {i["key"] for i in refs["items"]} == {"schoenfeld 2017", "badillo 2002"}

    out = await post_bib(auth_client, BIB.encode(), "x.bib", dry_run=False)
    assert out["new_studies"] == 3 and out["invalid"] == 0
    assert out["references_linked"] == 2  # both references now point at their study

    studies = (await auth_client.get("/api/publications")).json()
    assert len(studies) == 3
    doses = next(p for p in studies if p["year"] == 2017)
    assert doses["doi"] == "10.1080/02640414.2016.1210197"
    assert doses["methodological_quality"] == "not_assessed"  # never inferred

    sheet = (await auth_client.get(f"/api/publications/{doses['id']}")).json()
    assert [a["name"] for a in sheet["authors"]] == [
        "Schoenfeld, Brad J.",
        "Ogborn, Dan",
        "Krieger, James W.",
    ]
    people = (await auth_client.get("/api/persons?q=schoenfeld")).json()
    assert people[0]["name"] == "Schoenfeld, Brad J."

    refs = (await auth_client.get("/api/references?linked=true")).json()
    assert len(refs["items"]) == 2


async def test_importing_twice_adds_nothing(auth_client):
    await post_bib(auth_client, BIB.encode(), "x.bib", dry_run=False)
    again = await post_bib(auth_client, BIB.encode(), "x.bib", dry_run=False)
    assert again["new_studies"] == 0 and again["existing_studies"] == 3
    assert len((await auth_client.get("/api/publications")).json()) == 3
    # the authors were reused, not duplicated
    assert len((await auth_client.get("/api/persons?q=ogborn")).json()) == 1


async def test_zotero_zip_brings_the_pdf_linked_to_its_study(auth_client):
    pdf = make_pdf([["Dose-response relationship between weekly volume and hypertrophy."]])
    data = zip_with(BIB, {"files/12/Schoenfeld et al. - 2017.pdf": pdf})

    preview = await post_bib(auth_client, data, "coleccion.zip")
    assert preview["has_files"] is True
    pending = [i for i in preview["items"] if i["attachment"] == "pending"]
    assert len(pending) == 1 and pending[0]["attachment_name"].endswith(".pdf")

    out = await post_bib(auth_client, data, "coleccion.zip", dry_run=False)
    assert out["files_imported"] == 1
    item = next(i for i in out["items"] if i["attachment"] == "imported")
    source = (await auth_client.get(f"/api/sources/{item['source_id']}")).json()
    assert source["publication_id"] == item["publication_id"]
    assert [a["name"] for a in source["authors"]][0] == "Schoenfeld, Brad J."
    assert "estudios" in source["sections"]
    await run_jobs()
    processed = (await auth_client.get(f"/api/sources/{item['source_id']}")).json()
    assert processed["status"] == "ready"  # its fragments can be cited


async def test_a_file_that_is_not_a_bibliography_is_refused(auth_client):
    r = await auth_client.post(
        "/api/imports/bibliography", files={"file": ("notas.txt", b"solo texto")}
    )
    assert r.status_code == 400
    r = await auth_client.post(
        "/api/imports/bibliography", files={"file": ("vacio.zip", zip_with("", {}, "leeme.txt"))}
    )
    assert r.status_code == 400 and ".bib" in r.json()["detail"]


async def test_importing_needs_a_session(client):
    r = await client.post("/api/imports/bibliography", files={"file": ("x.bib", BIB.encode())})
    assert r.status_code == 401
