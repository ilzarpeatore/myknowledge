import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy import update

from kos.config import get_settings
from kos.db import get_sessionmaker
from kos.jobs import queue, worker
from kos.models import Job, JobStatus

calls: list[str] = []


@worker.handler("test.ok")
async def _ok(ctx: worker.JobContext):
    calls.append(ctx.payload["value"])
    await ctx.progress(0.5)
    return {"echo": ctx.payload["value"]}


@worker.handler("test.flaky")
async def _flaky(ctx: worker.JobContext):
    if ctx.attempt < 2:
        raise RuntimeError("transient")
    return {"attempt": ctx.attempt}


@worker.handler("test.bad_input")
async def _bad(ctx: worker.JobContext):
    raise worker.PermanentJobError("unsupported format")


async def run(n: int = 1) -> None:
    for _ in range(n):
        await worker.run_once(get_sessionmaker(), get_settings(), "test-worker")


async def test_job_runs_to_completion(db):
    job = await queue.enqueue(db, "test.ok", {"value": "a"})
    await run()
    await db.refresh(job)
    assert job.status == JobStatus.completed
    assert job.result == {"echo": "a"}
    assert job.progress == 1.0 and job.attempts == 1 and job.finished_at


async def test_transient_failure_is_retried(db):
    job = await queue.enqueue(db, "test.flaky", max_attempts=3)
    await run()
    await db.refresh(job)
    assert job.status == JobStatus.pending and "transient" in job.last_error
    await run()
    await db.refresh(job)
    assert job.status == JobStatus.completed and job.result == {"attempt": 2}


async def test_retries_stop_at_max_attempts(db):
    job = await queue.enqueue(db, "test.flaky", max_attempts=1)
    await run()
    await db.refresh(job)
    assert job.status == JobStatus.failed


async def test_permanent_error_is_not_retried(db):
    job = await queue.enqueue(db, "test.bad_input", max_attempts=5)
    await run()
    await db.refresh(job)
    assert job.status == JobStatus.failed and job.attempts == 1


async def test_unknown_kind_fails_permanently(db):
    job = await queue.enqueue(db, "does.not.exist")
    await run()
    await db.refresh(job)
    assert job.status == JobStatus.failed
    assert "no handler" in job.last_error


async def test_future_jobs_wait(db):
    job = await queue.enqueue(
        db, "test.ok", {"value": "later"}, run_after=datetime.now(UTC) + timedelta(hours=1)
    )
    await run()
    await db.refresh(job)
    assert job.status == JobStatus.pending


async def test_stale_lease_is_reclaimed(db):
    job = await queue.enqueue(db, "test.ok", {"value": "crashed"})
    await db.execute(
        update(Job)
        .where(Job.id == job.id)
        .values(
            status=JobStatus.processing,
            locked_by="dead-worker",
            locked_at=datetime.now(UTC) - timedelta(days=1),
            attempts=1,
        )
    )
    await db.commit()
    await run()
    await db.refresh(job)
    assert job.status == JobStatus.completed and job.attempts == 2


async def test_concurrent_workers_never_claim_the_same_job(db):
    calls.clear()
    for i in range(10):
        await queue.enqueue(db, "test.ok", {"value": str(i)})
    sm, s = get_sessionmaker(), get_settings()
    await asyncio.gather(*(worker.run_once(sm, s, f"w{i}") for i in range(10)))
    assert sorted(calls) == [str(i) for i in range(10)]


async def test_cancel_via_api(auth_client, db):
    job = await queue.enqueue(db, "test.ok", {"value": "x"})
    r = await auth_client.post(f"/api/jobs/{job.id}/cancel")
    assert r.status_code == 204
    await db.refresh(job)
    assert job.status == JobStatus.cancelled
    assert (await auth_client.post(f"/api/jobs/{job.id}/cancel")).status_code == 409
    await run()
    await db.refresh(job)
    assert job.status == JobStatus.cancelled


async def test_status_reports_real_counts(auth_client, db):
    await queue.enqueue(db, "test.ok", {"value": "1"})
    await queue.enqueue(db, "test.ok", {"value": "2"})
    await run()
    body = (await auth_client.get("/api/status")).json()
    assert body["jobs"]["completed"] == 1 and body["jobs"]["pending"] == 1
    assert body["max_upload_mb"] == 1
    listed = (await auth_client.get("/api/jobs")).json()
    assert len(listed) == 2


async def test_a_restarted_worker_takes_back_its_unfinished_jobs(db):
    """A worker killed mid-job (e.g. out of memory) restarts with the same id in its
    container: its job is put back at once instead of waiting for the lease."""
    job = await queue.enqueue(db, "demo.kind", {})
    claimed = await queue.claim_next(db, "host:1", lease_seconds=900)
    assert claimed.id == job.id and claimed.status == JobStatus.processing
    assert await queue.claim_next(db, "host:1", lease_seconds=900) is None  # still leased
    assert await queue.release_own(db, "other:7") == 0  # someone else's: untouched
    assert await queue.release_own(db, "host:1") == 1
    again = await queue.claim_next(db, "host:1", lease_seconds=900)
    assert again.id == job.id and again.attempts == 2


abandoned: list[str] = []


@worker.handler("test.crashes")
async def _crashes(ctx: worker.JobContext):
    raise AssertionError("must not run again once its attempts are used up")


@worker.on_abandon("test.crashes")
async def _crashes_abandoned(ctx: worker.JobContext):
    abandoned.append(ctx.payload["value"])


async def test_a_job_that_kills_the_worker_every_time_is_given_up(db):
    """Out of memory: the worker dies during the job, restarts and takes it back.
    Once its attempts are used up it must fail instead of killing the worker forever."""
    job = await queue.enqueue(db, "test.crashes", {"value": "pdf"}, max_attempts=2)
    for _ in range(2):  # two runs that never got to record their end
        claimed = await queue.claim_next(db, "host:1", lease_seconds=900)
        assert claimed.status == JobStatus.processing
        await queue.release_own(db, "host:1")
    await run()
    await db.refresh(job)
    assert job.status == JobStatus.failed and job.attempts == 2
    assert "sin memoria" in job.last_error and job.finished_at is not None
    assert abandoned == ["pdf"]
    await run()  # nothing left to claim
    await db.refresh(job)
    assert job.status == JobStatus.failed


# ---- lanes: a light worker only for AI work --------------------------------------------


@worker.handler("test.ai", lane="ai")
async def _ai(ctx: worker.JobContext):
    calls.append("ai:" + ctx.payload["value"])
    return None


def test_each_kind_knows_its_lane():
    assert worker.lane_of("test.ai") == "ai"
    assert worker.lane_of("test.ok") == "default"
    assert worker.lane_of("source.extract") == "default"  # Docling, memory-heavy
    assert worker.lane_of("source.extract_knowledge") == "ai"  # waits for the model
    assert worker.lane_of("chapter.summarize") == "ai"
    assert worker.lane_of("unknown.kind") == "default"  # anything new stays heavy
    # a worker on every lane takes everything; one on «ai» only its own kinds
    assert worker.kinds_in(["default", "ai"]) is None
    only_ai = worker.kinds_in(["ai"])
    assert "test.ai" in only_ai and "test.ok" not in only_ai
    assert "source.extract" not in only_ai and "source.embed" not in only_ai


async def test_the_ai_worker_leaves_the_heavy_work_alone(db):
    """The point of the second worker: a long document never blocks the AI queue."""
    heavy = await queue.enqueue(db, "test.ok", {"value": "documento"})
    light = await queue.enqueue(db, "test.ai", {"value": "resumen"})
    calls.clear()

    ai_kinds = worker.kinds_in(["ai"])
    # the light worker skips the older heavy job and takes the AI one
    assert await worker.run_once(get_sessionmaker(), get_settings(), "ai-worker", ai_kinds)
    assert calls == ["ai:resumen"]
    assert not await worker.run_once(get_sessionmaker(), get_settings(), "ai-worker", ai_kinds)

    await db.refresh(heavy)
    await db.refresh(light)
    assert heavy.status == JobStatus.pending and light.status == JobStatus.completed

    # the main worker (every lane) still does the heavy one
    assert await worker.run_once(get_sessionmaker(), get_settings(), "main-worker")
    await db.refresh(heavy)
    assert heavy.status == JobStatus.completed and calls == ["ai:resumen", "documento"]


async def test_a_worker_with_no_kinds_claims_nothing(db):
    await queue.enqueue(db, "test.ok", {"value": "x"})
    assert await queue.claim_next(db, "idle", 60, []) is None
