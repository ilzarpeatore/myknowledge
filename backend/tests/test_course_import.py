"""A whole course from its folder: the plan (modules, lessons, titles, order), the
browser flow (plan → upload each file → build) and the .zip flow."""

import io
import zipfile

import pytest

from kos.study.course_import import CourseImportError, clean_title, plan

from .pdfgen import make_pdf
from .test_knowledge import run_jobs

TREE = [
    ("Curso de fuerza/01 Fundamentos/01 Introducción.pdf", 1000),
    ("Curso de fuerza/01 Fundamentos/02 Adaptaciones_neuronales.pdf", 2000),
    ("Curso de fuerza/01 Fundamentos/10 Repaso.pdf", 10),
    ("Curso de fuerza/01 Fundamentos/9 Fuerza máxima.pdf", 10),
    ("Curso de fuerza/02 Programación/Clase 1 - Volumen/diapositivas.pptx", 500),
    ("Curso de fuerza/02 Programación/Clase 1 - Volumen/grabación.mp4", 900_000),
    ("Curso de fuerza/02 Programación/Clase 1 - Volumen/grabación.vtt", 50),
    ("Curso de fuerza/Bibliografía.pdf", 300),
    ("Curso de fuerza/.DS_Store", 6),
    ("Curso de fuerza/__MACOSX/01 Fundamentos/._x.pdf", 6),
    ("Curso de fuerza/01 Fundamentos/hoja.xlsx", 6),
]


def test_titles_lose_their_ordering_numbers():
    assert clean_title("01 Introducción.pdf", is_file=True) == "Introducción"
    assert clean_title("Módulo 3 - Nutrición") == "Nutrición"
    assert clean_title("Clase 2. Volumen semanal") == "Volumen semanal"
    assert clean_title("2.1_Fuerza_explosiva.pdf", is_file=True) == "Fuerza explosiva"
    assert clean_title("2024") == "2024"  # a title that is only a number stays


def test_the_folder_becomes_modules_and_lessons():
    p = plan(TREE).as_dict()
    assert p["title"] == "Curso de fuerza"
    assert [m["title"] for m in p["modules"]] == ["Fundamentos", "Programación"]
    fund = p["modules"][0]["lessons"]
    # «9» before «10»: natural order
    assert [les["title"] for les in fund] == [
        "Introducción",
        "Adaptaciones neuronales",
        "Fuerza máxima",
        "Repaso",
    ]
    prog = p["modules"][1]["lessons"]
    assert [les["title"] for les in prog] == ["Volumen"]  # a sub-folder is one lesson
    files = {f["name"]: f for f in prog[0]["files"]}
    assert files["diapositivas.pptx"]["role"] == "slides"
    assert files["grabación.vtt"]["role"] == "transcript"
    assert files["grabación.mp4"]["source_title"] == "Volumen — grabación"
    assert fund[0]["files"][0]["source_title"] == "Introducción"
    assert [f["name"] for f in p["materials"]] == ["Bibliografía.pdf"]
    assert p["unsupported"] == ["Curso de fuerza/01 Fundamentos/hoja.xlsx"]
    assert len(p["ignored"]) == 2
    c = p["counts"]
    assert (c["modules"], c["lessons"], c["files"], c["media_files"]) == (2, 5, 8, 1)


def test_a_flat_folder_is_one_module_with_a_lesson_per_file():
    p = plan([("Clase 2.pdf", 1), ("Clase 1.pdf", 1)], title="Taller").as_dict()
    assert p["title"] == "Taller" and len(p["modules"]) == 1
    assert [les["title"] for les in p["modules"][0]["lessons"]] == ["Clase 1", "Clase 2"]


def test_nothing_usable_is_refused():
    with pytest.raises(CourseImportError):
        plan([("x/hoja.xlsx", 1), ("x/.DS_Store", 1)])


def pdf(text: str) -> bytes:
    return make_pdf([[text]])


async def test_the_browser_flow_plans_uploads_and_builds_the_course(auth_client):
    paths = [
        ("Curso/01 Fundamentos/01 Introducción.pdf", pdf("Introducción a la fuerza")),
        ("Curso/01 Fundamentos/02 Adaptaciones.pdf", pdf("Adaptaciones neuronales")),
        ("Curso/02 Programación/01 Volumen.pdf", pdf("Volumen semanal")),
    ]
    r = await auth_client.post(
        "/api/courses/import/plan",
        json={"paths": [{"path": p, "size": len(d)} for p, d in paths]},
    )
    assert r.status_code == 200, r.text
    the_plan = r.json()
    assert the_plan["counts"]["lessons"] == 3
    titles = {
        f["path"]: f["source_title"]
        for m in the_plan["modules"]
        for les in m["lessons"]
        for f in les["files"]
    }
    sources = {}
    for path, data in paths:
        up = await auth_client.post(
            "/api/sources",
            files={"file": (path.rsplit("/", 1)[-1], data)},
            data={"title": titles[path], "section": "cursos"},
        )
        assert up.status_code == 200, up.text
        sources[path] = up.json()["source"]["id"]
    r = await auth_client.post(
        "/api/courses/import/build",
        json={"plan": the_plan, "sources": sources, "teacher": {"name": "Ibon Suberbiola"}},
    )
    assert r.status_code == 201, r.text
    out = r.json()
    assert (out["modules"], out["lessons"], out["materials_linked"]) == (2, 3, 3)
    # Each lesson knows which stretch of material it covers. Without it the lesson had
    # its file in `course_materials` and nothing in `lesson_parts`, and every lesson of
    # an imported course answered «No hay texto en este material».
    assert out["lesson_parts"] == 3
    course = (await auth_client.get(f"/api/courses/{out['course_id']}")).json()
    assert course["title"] == "Curso"
    assert [m["title"] for m in course["modules"]] == ["Fundamentos", "Programación"]
    first = course["modules"][0]["lessons"][0]
    assert first["title"] == "Introducción" and first["materials"][0]["title"] == "Introducción"
    # the teacher is the course's and the author of its files
    src = (await auth_client.get(f"/api/sources/{sources[paths[0][0]]}")).json()
    assert [a["name"] for a in src["authors"]] == ["Ibon Suberbiola"]
    assert "cursos" in src["sections"]
    # and the reading can actually be prepared: text, no reason not to, and a header
    # that links back to the file it is made of
    await run_jobs()
    study = (await auth_client.get(f"/api/lessons/{first['id']}/study")).json()
    assert study["estimate"]["tokens"] > 0
    assert study["estimate"]["no_text"] is None
    assert [p["source"]["title"] for p in study["parts"]] == ["Introducción"]
    # the file says which lesson uses it, not only which course
    rel = (await auth_client.get(f"/api/sources/{sources[paths[0][0]]}/related")).json()
    assert [(c["title"], c["lesson"]["title"]) for c in rel["courses"]] == [
        ("Curso", "Introducción")
    ]


def zip_of(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


async def test_the_zip_flow_previews_then_creates_everything(auth_client):
    data = zip_of(
        {
            "Mi curso/01 Bases/01 Qué es la fuerza.pdf": pdf("Qué es la fuerza"),
            "Mi curso/01 Bases/02 Tipos.pdf": pdf("Tipos de fuerza"),
            "Mi curso/02 Práctica/Clase 1/apuntes.md": b"# Apuntes\n\nSeries y repeticiones.\n",
            "Mi curso/notas.xlsx": b"x",
        }
    )
    preview = await auth_client.post("/api/imports/course", files={"file": ("curso.zip", data)})
    assert preview.status_code == 200, preview.text
    assert preview.json()["dry_run"] is True
    assert preview.json()["plan"]["counts"]["lessons"] == 3
    assert (await auth_client.get("/api/courses")).json() == []  # nothing yet

    r = await auth_client.post(
        "/api/imports/course",
        files={"file": ("curso.zip", data)},
        data={"dry_run": "false"},
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["failed"] == [] and out["materials_linked"] == 3
    course = (await auth_client.get(f"/api/courses/{out['course_id']}")).json()
    assert [m["title"] for m in course["modules"]] == ["Bases", "Práctica"]
    await run_jobs()
    # importing it again reuses the same files: nothing is stored twice
    again = await auth_client.post(
        "/api/imports/course",
        files={"file": ("curso.zip", data)},
        data={"dry_run": "false"},
    )
    sources = (await auth_client.get("/api/sources?limit=50")).json()
    assert sources["total"] == 3 and again.json()["materials_linked"] == 3


async def test_the_preview_keeps_the_zip_so_it_only_travels_once(auth_client):
    """The preview parks the .zip and names it; the import sends that name back.
    Uploading the same gigabytes twice is what this avoids."""
    data = zip_of(
        {
            "Mi curso/01 Bases/01 Que es la fuerza.pdf": pdf("Que es la fuerza"),
            "Mi curso/02 Practica/Clase 1/apuntes.md": b"# Apuntes\n\nSeries.\n",
        }
    )
    preview = await auth_client.post("/api/imports/course", files={"file": ("curso.zip", data)})
    assert preview.status_code == 200, preview.text
    held = preview.json()["held_id"]
    assert held and preview.json()["held_hours"] >= 1

    r = await auth_client.post("/api/imports/course", data={"dry_run": "false", "held_id": held})
    assert r.status_code == 200, r.text
    assert r.json()["failed"] == [] and r.json()["materials_linked"] == 2

    # imported, so the .zip is not kept around: the same id is gone
    gone = await auth_client.post("/api/imports/course", data={"dry_run": "false", "held_id": held})
    assert gone.status_code == 410


async def test_an_unknown_held_id_asks_for_the_zip_again(auth_client):
    r = await auth_client.post(
        "/api/imports/course", data={"dry_run": "false", "held_id": "0" * 32}
    )
    assert r.status_code == 410
    r = await auth_client.post("/api/imports/course", data={"dry_run": "false", "held_id": "no"})
    assert r.status_code == 410


async def test_the_zip_and_a_held_id_together_are_refused(auth_client):
    r = await auth_client.post(
        "/api/imports/course",
        files={"file": ("curso.zip", zip_of({"c/a.md": b"# a"}))},
        data={"held_id": "0" * 32},
    )
    assert r.status_code == 400


async def test_neither_a_zip_nor_a_held_id_is_refused(auth_client):
    r = await auth_client.post("/api/imports/course", data={"dry_run": "true"})
    assert r.status_code == 400


async def test_a_file_that_is_not_a_zip_is_refused(auth_client):
    r = await auth_client.post(
        "/api/imports/course", files={"file": ("curso.zip", b"no soy un zip")}
    )
    assert r.status_code == 400
