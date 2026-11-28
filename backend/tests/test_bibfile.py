# ruff: noqa: E501  (test data on one line)
"""Importing a bibliography export (.bib / .ris, e.g. from Zotero) as studies."""

from sqlalchemy import select

from kos.evidence import bibfile
from kos.models import Publication, Reference

BIB = r"""
@article{schoenfeld2017,
  title = {Dose-response relationship between weekly {resistance} training volume and increases in muscle mass},
  author = {Schoenfeld, Brad J. and Ogborn, Dan and Krieger, James W.},
  journal = {Journal of Sports Sciences},
  year = 2017,
  doi = {10.1080/02640414.2016.1210197},
}
@comment{ignored}
@book{libro, title = "Ciencia y desarrollo de la fuerza", author = {Zatsiorsky, V. and Kraemer, W.}, year = {2006}}
"""
RIS = """TY  - JOUR
TI  - Proximity to failure and hypertrophy
AU  - Refalo, Martin C.
AU  - Helms, Eric R.
PY  - 2023
DO  - 10.1007/s40279-022-01784-y
JO  - Sports Medicine
ER  -
TY  - JOUR
AU  - Sin título
ER  -
"""


def test_parsers_read_what_a_study_needs():
    b = bibfile.parse("x.bib", BIB)
    assert [e["year"] for e in b] == [2017, 2006]
    assert b[0]["title"].startswith("Dose-response relationship between weekly resistance")
    assert b[0]["authors_text"] == "Schoenfeld, Brad J.; Ogborn, Dan; Krieger, James W."
    assert (
        b[0]["doi"] == "10.1080/02640414.2016.1210197" and b[0]["record_type"] == "journal-article"
    )
    r = bibfile.parse("x.ris", RIS)
    assert (
        len(r) == 1
        and r[0]["journal"] == "Sports Medicine"
        and r[0]["authors_text"] == "Refalo, Martin C.; Helms, Eric R."
    )


async def test_import_creates_studies_once_and_links_references(auth_client, db):
    db.add(Reference(key="refalo 2023", first_author="Refalo", year=2023))
    await db.commit()
    files = {"file": ("zotero.ris", RIS.encode())}
    r = (await auth_client.post("/api/publications/import", files=files)).json()
    assert r == {"entries": 1, "created": 1, "existing": 0, "linked_references": 1, "errors": []}
    r2 = (
        await auth_client.post(
            "/api/publications/import", files={"file": ("zotero.bib", BIB.encode())}
        )
    ).json()
    assert r2["created"] == 2
    again = (await auth_client.post("/api/publications/import", files=files)).json()
    assert again["created"] == 0 and again["existing"] == 1
    assert len((await db.scalars(select(Publication))).all()) == 3
    bad = await auth_client.post("/api/publications/import", files={"file": ("x.txt", b"hola")})
    assert bad.status_code == 400
