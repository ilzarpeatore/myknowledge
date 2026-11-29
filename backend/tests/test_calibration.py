"""Calibration report: thresholds measured against your decisions, cost vs estimate."""

from decimal import Decimal

from kos.ai import calibration
from kos.models import AIRun, Job, JobStatus, ReviewTask


def merge(i, score, status, note=None):
    return ReviewTask(
        kind="entity_merge",
        subject_key=f"cal-{i}",
        payload={"score": score, "found_by": "meaning"},
        status=status,
        resolution_note=note,
    )


def test_analyse_needs_enough_decisions():
    out = calibration.analyse([(0.95, True)] * 5, 0.93)
    assert out["suggestion"] is None and "faltan datos" in out["verdict"]


def test_analyse_says_raise_when_you_reject_what_is_near_the_threshold():
    rows = [(0.93, False)] * 15 + [(0.94, False)] * 5 + [(0.97, True)] * 10 + [(0.98, True)] * 4
    out = calibration.analyse(rows, 0.93)
    assert out["suggestion"] == 0.96 and "subirlo" in out["verdict"]
    assert out["buckets"][0] == {"from": 0.92, "to": 0.94, "accepted": 0, "rejected": 15}


def test_analyse_says_lower_when_you_accept_everything():
    out = calibration.analyse([(0.93, True)] * 15 + [(0.97, True)] * 10, 0.93)
    assert out["suggestion"] == 0.91 and "bajar" in out["verdict"]


def test_analyse_well_placed():
    rows = [(0.93, True)] * 8 + [(0.93, False)] * 5 + [(0.97, True)] * 10
    assert calibration.analyse(rows, 0.93)["verdict"] == "bien situado"


async def test_report_counts_only_your_decisions_and_compares_costs(auth_client, db):
    for i in range(12):
        db.add(merge(i, 0.935, "rejected"))
    for i in range(12, 22):
        db.add(merge(i, 0.975, "accepted"))
    db.add(merge(99, 0.94, "rejected", note="IA: distintos. No son lo mismo."))
    job = Job(kind="concept.define", status=JobStatus.completed, payload={})
    calibration.note_estimate(job, {"cost_usd": 0.01})
    db.add(job)
    await db.flush()
    db.add(
        AIRun(
            task="define",
            job_id=job.id,
            model_requested="m",
            status="completed",
            input_tokens=1000,
            output_tokens=100,
            cost_usd=Decimal("0.02"),
        )
    )
    await db.commit()

    r = (await auth_client.get("/api/ai/calibration")).json()
    dup = next(t for t in r["thresholds"] if t["key"] == "duplicates_meaning")
    assert dup["decisions"] == 22 and dup["ai_closed"] == 1
    assert dup["suggestion"] == 0.96, dup
    assert any(t["key"] == "search_semantic" and "a mano" in t["verdict"] for t in r["thresholds"])
    define = next(c for c in r["costs"] if c["task"] == "define")
    assert define["jobs_with_estimate"] == 1 and define["ratio_median"] == 2.0
    assert "corta" in define["verdict"]


async def test_report_needs_a_session(client):
    assert (await client.get("/api/ai/calibration")).status_code == 401
