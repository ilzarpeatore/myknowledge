"""Searching studies outside the library (PubMed, Semantic Scholar), bringing their
record in, the open-access copy (Unpaywall) and finding the DOI that a reference
lacks (Crossref).

No registry is ever called: a MockTransport answers with real-shaped responses.
"""

import httpx
import pytest

from kos.evidence import intake
from kos.evidence import registries as reg
from kos.references import service as refs

from .test_knowledge import run_jobs

PUBMED_SEARCH = {"esearchresult": {"count": "2", "idlist": ["28834797", "30558493"]}}
PUBMED_SUMMARY = {
    "result": {
        "uids": ["28834797", "30558493"],
        "28834797": {
            "uid": "28834797",
            "title": "Dose-response relationship between weekly resistance training volume "
            "and increases in muscle mass: A systematic review and meta-analysis.",
            "authors": [
                {"name": "Schoenfeld BJ"},
                {"name": "Ogborn D"},
                {"name": "Krieger JW"},
            ],
            "pubdate": "2017 Jun",
            "fulljournalname": "Journal of sports sciences",
            "pubtype": ["Journal Article", "Review"],
            "articleids": [
                {"idtype": "pubmed", "value": "28834797"},
                {"idtype": "doi", "value": "10.1080/02640414.2016.1210197"},
            ],
        },
        "30558493": {
            "uid": "30558493",
            "title": "Effects of Resistance Training Frequency.",
            "authors": [{"name": "Grgic J"}],
            "pubdate": "2018",
            "source": "Sports Med",
            "articleids": [{"idtype": "pubmed", "value": "30558493"}],
        },
    }
}
S2_SEARCH = {
    "total": 1,
    "data": [
        {
            "paperId": "abc123def456",
            "title": "Velocity-based training: a review",
            "abstract": "Load-velocity profiling for prescription.",
            "year": 2021,
            "venue": "Sports Medicine",
            "externalIds": {"DOI": "10.1007/s40279-021-01465-2", "CorpusId": 7},
            "authors": [{"name": "Weakley J"}, {"name": "Mann B"}],
            "openAccessPdf": {"url": "https://repo.example.org/vbt.pdf", "status": "GREEN"},
            "publicationTypes": ["Review"],
            "citationCount": 120,
            "url": "https://www.semanticscholar.org/paper/abc123def456",
        }
    ],
}
UNPAYWALL = {
    "doi": "10.1080/02640414.2016.1210197",
    "is_oa": True,
    "journal_is_oa": False,
    "best_oa_location": {
        "url_for_pdf": "https://repo.example.org/dose-response.pdf",
        "url_for_landing_page": "https://repo.example.org/record/1",
        "license": "cc-by",
        "version": "acceptedVersion",
        "host_type": "repository",
    },
}
CROSSREF_QUERY = {
    "message": {
        "items": [
            {
                "DOI": "10.1519/SSC.0000000000000218",
                "title": [
                    "Application of the Repetitions in Reserve-Based Rating of Perceived"
                    " Exertion Scale for Resistance Training"
                ],
                "issued": {"date-parts": [[2016, 8]]},
                "container-title": ["Strength and Conditioning Journal"],
                "author": [{"family": "Helms", "given": "Eric R."}],
                "type": "journal-article",
            },
            {
                "DOI": "10.1000/other",
                "title": ["Something entirely different about nutrition"],
                "issued": {"date-parts": [[2016]]},
            },
        ]
    }
}


@pytest.fixture
def registries(monkeypatch):
    """Answers for PubMed, Semantic Scholar, Unpaywall and Crossref queries."""
    calls: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path, host = request.url.path, request.url.host
        if path.endswith("/esearch.fcgi"):
            return httpx.Response(200, json=PUBMED_SEARCH)
        if path.endswith("/esummary.fcgi"):
            ids = request.url.params.get("id", "").split(",")
            result = {
                uid: PUBMED_SUMMARY["result"][uid] for uid in ids if uid in PUBMED_SUMMARY["result"]
            }
            return httpx.Response(200, json={"result": result})
        if path.endswith("/efetch.fcgi"):
            return httpx.Response(200, text="Resumen del artículo en texto plano.")
        if path == "/graph/v1/paper/search":
            return httpx.Response(200, json=S2_SEARCH)
        if path.startswith("/graph/v1/paper/"):
            return httpx.Response(200, json=S2_SEARCH["data"][0])
        if host == "api.unpaywall.org":
            if path.endswith(UNPAYWALL["doi"]):
                return httpx.Response(200, json=UNPAYWALL)
            return httpx.Response(404, json={})
        if path == "/works":
            return httpx.Response(200, json=CROSSREF_QUERY)
        return httpx.Response(404, json={})

    monkeypatch.setattr(reg, "TRANSPORT", httpx.MockTransport(handle))
    monkeypatch.setenv("KOS_UNPAYWALL_EMAIL", "contacto@example.org")
    from kos.config import get_settings

    get_settings.cache_clear()
    yield calls
    get_settings.cache_clear()


def test_pubmed_records_are_parsed_into_plain_fields():
    record = reg.parse_pubmed_summary("28834797", PUBMED_SUMMARY["result"]["28834797"])
    assert record.source == "pubmed" and record.external_id == "28834797"
    assert record.title.startswith("Dose-response relationship")
    assert record.authors == ["Schoenfeld BJ", "Ogborn D", "Krieger JW"]
    assert (record.year, record.doi) == (2017, "10.1080/02640414.2016.1210197")
    assert record.journal == "Journal of sports sciences"
    assert record.url == "https://pubmed.ncbi.nlm.nih.gov/28834797/"


def test_semantic_scholar_records_carry_the_open_access_pdf():
    record = reg.parse_s2(S2_SEARCH["data"][0])
    assert record.doi == "10.1007/s40279-021-01465-2"
    assert record.pdf_url == "https://repo.example.org/vbt.pdf"
    assert record.citations == 120 and record.year == 2021


async def test_search_from_the_app_says_what_is_already_in_estudios(auth_client, registries):
    r = await auth_client.get("/api/registries/search?q=resistance training volume")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["source"] == "pubmed" and len(out["items"]) == 2
    assert out["items"][0]["publication_id"] is None
    # only the words typed are sent, nothing else
    sent = [c for c in registries if c.url.path.endswith("/esearch.fcgi")][0]
    assert sent.url.params["term"] == "resistance training volume"

    r = await auth_client.get("/api/registries/search?q=velocity&source=semantic_scholar")
    assert r.json()["items"][0]["pdf_url"] == "https://repo.example.org/vbt.pdf"

    r = await auth_client.get("/api/registries/search?q=ab")
    assert r.status_code == 422  # too short


async def test_importing_a_result_creates_the_study_its_authors_and_links_references(
    auth_client, registries
):
    slides = "# Volumen\n\nMás series no siempre es mejor (Schoenfeld et al., 2017).\n"
    await auth_client.post("/api/sources", files={"file": ("curso.md", slides.encode())})
    await run_jobs()

    r = await auth_client.post(
        "/api/registries/import", json={"source": "pubmed", "external_id": "28834797"}
    )
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["created"] is True and out["references_linked"] == 1
    assert "Schoenfeld BJ" in out["new_authors"]

    sheet = (await auth_client.get(f"/api/publications/{out['publication_id']}")).json()
    assert sheet["doi"] == "10.1080/02640414.2016.1210197"
    assert sheet["methodological_quality"] == "not_assessed"
    assert [a["name"] for a in sheet["authors"]][0] == "Schoenfeld BJ"
    assert sheet["abstract"] == "Resumen del artículo en texto plano."

    # importing it again finds the one that is already there
    again = await auth_client.post(
        "/api/registries/import", json={"source": "pubmed", "external_id": "28834797"}
    )
    assert again.json()["created"] is False
    assert len((await auth_client.get("/api/publications")).json()) == 1


async def test_unpaywall_says_where_the_free_copy_is(auth_client, registries):
    imported = (
        await auth_client.post(
            "/api/registries/import", json={"source": "pubmed", "external_id": "28834797"}
        )
    ).json()
    r = await auth_client.get(f"/api/publications/{imported['publication_id']}/open-access")
    assert r.status_code == 200, r.text
    oa = r.json()
    assert oa["is_oa"] is True and oa["license"] == "cc-by"
    assert oa["pdf_url"] == "https://repo.example.org/dose-response.pdf"
    # only the DOI and the contact address you configured are sent
    asked = [c for c in registries if c.url.host == "api.unpaywall.org"][0]
    assert asked.url.params["email"] == "contacto@example.org"


async def test_without_a_contact_address_unpaywall_is_not_used(
    auth_client, registries, monkeypatch
):
    monkeypatch.delenv("KOS_UNPAYWALL_EMAIL", raising=False)
    monkeypatch.setenv("KOS_CROSSREF_MAILTO", "")
    from kos.config import get_settings

    get_settings.cache_clear()
    imported = (
        await auth_client.post(
            "/api/registries/import", json={"source": "pubmed", "external_id": "28834797"}
        )
    ).json()
    r = await auth_client.get(f"/api/publications/{imported['publication_id']}/open-access")
    assert r.status_code == 409 and "página IA" in r.json()["detail"]
    assert not [c for c in registries if c.url.host == "api.unpaywall.org"]


async def test_the_open_access_pdf_arrives_in_the_library_linked_to_its_study(
    auth_client, registries, monkeypatch
):
    from .pdfgen import make_pdf

    pdf = make_pdf([["Dose-response relationship between weekly volume and hypertrophy."]])

    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/dose-response.pdf":
            return httpx.Response(200, content=pdf, headers={"content-type": "application/pdf"})
        if request.url.path == "/trampa.pdf":
            return httpx.Response(200, content=b"<html>no soy un pdf</html>")
        return httpx.Response(404)

    monkeypatch.setattr(intake, "TRANSPORT", httpx.MockTransport(serve))
    monkeypatch.setattr(intake, "_private", lambda host: False)

    imported = (
        await auth_client.post(
            "/api/registries/import",
            json={"source": "pubmed", "external_id": "28834797", "download_pdf": True},
        )
    ).json()
    assert imported["pdf_error"] is None, imported
    source_id = imported["pdf"]["source_id"]
    source = (await auth_client.get(f"/api/sources/{source_id}")).json()
    assert source["publication_id"] == imported["publication_id"]
    assert source["versions"][0]["mime"] == "application/pdf"
    assert [a["name"] for a in source["authors"]][0] == "Schoenfeld BJ"
    await run_jobs()
    assert (await auth_client.get(f"/api/sources/{source_id}")).json()["status"] == "ready"

    # something that is not a PDF is refused, and nothing is added
    r = await auth_client.post(
        f"/api/publications/{imported['publication_id']}/open-access/download",
        json={"url": "https://repo.example.org/trampa.pdf"},
    )
    assert r.status_code == 409 and "no es un PDF" in r.json()["detail"]


async def test_an_address_inside_the_server_network_is_refused():
    for url in (
        "http://127.0.0.1:8000/x.pdf",
        "http://localhost/x.pdf",
        "file:///etc/passwd",
        "http://169.254.169.254/latest/meta-data",
    ):
        with pytest.raises(intake.DownloadError):
            await intake.check_url(url)


def test_a_doi_guess_needs_the_title_to_match():
    assert reg.title_similarity("Dose-response relationship", "dose response RELATIONSHIP") == 1.0
    assert reg.title_similarity("Dose-response relationship", "nutrición y masa muscular") == 0.0


async def test_the_dois_that_are_missing_are_looked_up(auth_client, registries, db):
    book = (
        "# Capítulo\n\nLa escala RIR ayuda a ajustar la carga.\n\n# Bibliografía\n\n"
        "1. Helms ER, Cronin J, Storey A, Zourdos MC. Application of the repetitions in"
        " reserve-based rating of perceived exertion scale for resistance training."
        " Strength Cond J. 2016;38(4):42-49.\n"
    )
    await auth_client.post("/api/sources", files={"file": ("libro.md", book.encode())})
    await run_jobs()
    status_ = (await auth_client.get("/api/references/fill-dois")).json()
    assert status_["pending"] == 1 and status_["in_flight"] is False

    r = await auth_client.post("/api/references/fill-dois")
    assert r.status_code == 202 and r.json()["checking"] == 1
    assert (await auth_client.get("/api/references/fill-dois")).json()["in_flight"] is True
    await run_jobs()

    listing = (await auth_client.get("/api/references")).json()
    helms = next(i for i in listing["items"] if i["key"].startswith("helms"))
    assert helms["doi"] == "10.1519/ssc.0000000000000218"
    assert await refs.fill_dois_pending(db) == 0


async def test_a_doi_lookup_by_hand_saves_nothing(auth_client, registries):
    r = await auth_client.post(
        "/api/references/doi-lookup",
        json={
            "title": "Application of the repetitions in reserve-based rating of perceived"
            " exertion scale for resistance training",
            "first_author": "Helms",
            "year": 2016,
        },
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["found"] is True and out["doi"] == "10.1519/ssc.0000000000000218"
    assert out["publication_id"] is None
    assert (await auth_client.get("/api/publications")).json() == []

    nothing = await auth_client.post(
        "/api/references/doi-lookup", json={"title": "un título que no existe en ningún sitio"}
    )
    assert nothing.json() == {"found": False}


async def test_searching_registries_needs_a_session(client):
    assert (await client.get("/api/registries/search?q=volumen")).status_code == 401
    assert (
        await client.post("/api/registries/import", json={"source": "pubmed", "external_id": "1"})
    ).status_code == 401


# ---- the contact address, set from the web instead of the server's .env ---------------


async def test_the_contact_address_is_set_from_the_web_and_only_goes_to_the_registries(
    auth_client, registries, monkeypatch
):
    """Nothing to configure on the server: Unpaywall works once you type an address."""
    monkeypatch.delenv("KOS_UNPAYWALL_EMAIL", raising=False)
    monkeypatch.setenv("KOS_CROSSREF_MAILTO", "")
    from kos.config import get_settings

    get_settings.cache_clear()

    before = (await auth_client.get("/api/settings/contact")).json()
    assert before == {"email": None, "source": None, "editable": True, "updated_at": None}

    imported = (
        await auth_client.post(
            "/api/registries/import", json={"source": "pubmed", "external_id": "28834797"}
        )
    ).json()
    pub = imported["publication_id"]
    # without an address Unpaywall is not called at all
    r = await auth_client.get(f"/api/publications/{pub}/open-access")
    assert r.status_code == 409 and "página IA" in r.json()["detail"]
    assert not [c for c in registries if c.url.host == "api.unpaywall.org"]

    bad = await auth_client.put("/api/settings/contact", json={"email": "no-es-un-correo"})
    assert bad.status_code == 400

    saved = await auth_client.put("/api/settings/contact", json={"email": " ana@example.org "})
    assert saved.status_code == 200, saved.text
    assert saved.json()["email"] == "ana@example.org" and saved.json()["source"] == "app"

    r = await auth_client.get(f"/api/publications/{pub}/open-access")
    assert r.status_code == 200, r.text
    asked = [c for c in registries if c.url.host == "api.unpaywall.org"]
    assert asked and asked[-1].url.params["email"] == "ana@example.org"
    # and the same address reaches PubMed and Crossref, nobody else
    await auth_client.get("/api/registries/search?q=resistance training")
    pubmed = [c for c in registries if c.url.path.endswith("/esearch.fcgi")][-1]
    assert pubmed.url.params["email"] == "ana@example.org"
    assert {c.url.host for c in registries} <= {
        "eutils.ncbi.nlm.nih.gov",
        "api.semanticscholar.org",
        "api.unpaywall.org",
        "api.crossref.org",
    }

    removed = await auth_client.delete("/api/settings/contact")
    assert removed.json()["email"] is None
    assert (await auth_client.get(f"/api/publications/{pub}/open-access")).status_code == 409


async def test_an_address_in_the_server_env_wins_and_cannot_be_changed_from_the_web(
    auth_client, registries
):
    out = (await auth_client.get("/api/settings/contact")).json()
    assert out == {
        "email": "contacto@example.org",
        "source": "environment",
        "editable": False,
        "updated_at": None,
    }
    r = await auth_client.put("/api/settings/contact", json={"email": "otra@example.org"})
    assert r.status_code == 400 and "KOS_CROSSREF_MAILTO" in r.json()["detail"]
