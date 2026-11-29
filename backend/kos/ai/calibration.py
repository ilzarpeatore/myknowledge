"""Calibration: are the thresholds and the cost estimates right for *your* library?

The thresholds were set on test material (PRUEBA files, see D-15 and D-23). Once you
use the app with real material, your decisions in Revisión say whether they are well
placed, and every AI job records what it was estimated to cost before it ran. This
module reads both and reports, without changing anything:

* **Thresholds with your decisions behind them.** Each kind of proposal you accept or
  reject (possible duplicates found by meaning, by name or during extraction; links
  between sources) is grouped by its score. If you reject most of what is just above
  the threshold, it is too low (it wastes your time); if you accept nearly everything,
  even at the threshold, it could be lowered to find more. Decisions taken by the AI
  (the duplicate judge closes the obvious «different») are counted apart: only yours
  calibrate.
* **Thresholds without a decision trail** (semantic search, same claim, similar
  passage, concept matching during extraction) are listed with where they are used,
  so they can be checked by hand with the guide in docs/CALIBRATION.md.
* **Estimated vs real cost** per AI task: jobs queued after this change carry
  ``estimate_usd`` and the real cost is the sum of their AI runs.

A suggestion needs at least ``MIN_DECISIONS`` of your decisions; with fewer it says how
many it has. Nothing here is applied by itself: thresholds are constants in the code.
"""

import uuid
from collections import defaultdict
from decimal import Decimal
from statistics import median
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kos.models import AIRun, Job, ReviewTask, SourceLink

MIN_DECISIONS = 20
STEP = 0.02
# Share of your «yes» above which a threshold is doing its job: below it most of what
# you review is noise.
GOOD_PRECISION = 0.5


def note_estimate(job: Job, estimate: dict[str, Any] | float | None) -> None:
    """Remember on the job what it was estimated to cost (USD) before it ran."""
    if isinstance(estimate, dict):
        estimate = estimate.get("cost_usd", estimate.get("usd"))
    if estimate is None:
        return
    job.payload = {**(job.payload or {}), "estimate_usd": round(float(estimate), 6)}


def _bucket(score: float) -> float:
    return round(int(score / STEP + 1e-9) * STEP, 2)


def analyse(
    rows: list[tuple[float, bool]], threshold: float, *, ai_closed: int = 0
) -> dict[str, Any]:
    """``rows``: (score, accepted) for each of your decisions."""
    buckets: dict[float, list[int]] = defaultdict(lambda: [0, 0])
    for score, ok in rows:
        buckets[_bucket(score)][0 if ok else 1] += 1
    table = [
        {"from": b, "to": round(b + STEP, 2), "accepted": a, "rejected": r}
        for b, (a, r) in sorted(buckets.items())
    ]
    n = len(rows)
    accepted = sum(1 for _, ok in rows if ok)
    out: dict[str, Any] = {
        "threshold": threshold,
        "decisions": n,
        "accepted": accepted,
        "rejected": n - accepted,
        "ai_closed": ai_closed,
        "buckets": table,
        "suggestion": None,
        "verdict": None,
    }
    if n < MIN_DECISIONS:
        out["verdict"] = f"faltan datos: {n} de {MIN_DECISIONS} decisiones tuyas"
        return out
    # the lowest edge from which at least GOOD_PRECISION of what you saw was a «yes»,
    # both from there up and in the band at the edge itself
    edges = sorted({b["from"] for b in table})
    suggestion = None
    for edge in edges:
        above = [ok for s, ok in rows if s >= edge]
        here = [ok for s, ok in rows if _bucket(s) == edge]  # the band right at it, too
        if (
            len(above) >= MIN_DECISIONS // 2
            and sum(above) / len(above) >= GOOD_PRECISION
            and sum(here) / len(here) >= GOOD_PRECISION
        ):
            suggestion = edge
            break
    near = [ok for s, ok in rows if s < threshold + 2 * STEP]
    precision_near = sum(near) / len(near) if near else None
    if suggestion is None:
        out["verdict"] = "rechazas casi todo: el umbral es bajo, súbelo o revisa la fuente"
        out["suggestion"] = round(max(s for s, _ in rows) + STEP, 2)
    elif suggestion > threshold + STEP / 2:
        out["verdict"] = (
            f"justo encima del umbral rechazas la mayoría: subirlo a {suggestion:.2f} "
            "te ahorraría revisiones"
        )
        out["suggestion"] = suggestion
    elif precision_near is not None and precision_near >= 0.9:
        out["verdict"] = (
            "aceptas casi todo, incluso en el umbral: se podría bajar un poco para "
            "encontrar más (lo que queda por debajo no se te propone, no se puede medir)"
        )
        out["suggestion"] = round(threshold - STEP, 2)
    else:
        out["verdict"] = "bien situado"
    if precision_near is not None:
        out["precision_near_threshold"] = round(precision_near, 2)
    return out


async def _merge_rows(db: AsyncSession) -> dict[str, tuple[list[tuple[float, bool]], int]]:
    tasks = (
        await db.scalars(
            select(ReviewTask).where(
                ReviewTask.kind == "entity_merge",
                ReviewTask.status.in_(["accepted", "rejected"]),
            )
        )
    ).all()
    out: dict[str, tuple[list[tuple[float, bool]], int]] = {
        "meaning": ([], 0),
        "name": ([], 0),
        "extraction": ([], 0),
    }
    for t in tasks:
        p = t.payload or {}
        how = p.get("found_by") or ("extraction" if p.get("origin") == "extraction" else "name")
        rows, ai_closed = out.setdefault(how, ([], 0))
        if (t.resolution_note or "").startswith("IA:"):
            out[how] = (rows, ai_closed + 1)
            continue
        try:
            rows.append((float(p.get("score") or 0), t.status == "accepted"))
        except (TypeError, ValueError):
            continue
    return out


async def thresholds(db: AsyncSession) -> list[dict[str, Any]]:
    from kos.analysis import ai_jobs, crossing, reports
    from kos.config import get_settings
    from kos.knowledge import duplicates, extraction

    merges = await _merge_rows(db)
    links = (
        await db.execute(
            select(SourceLink.score, SourceLink.status).where(
                SourceLink.origin.in_(["ai", "auto"]),
                SourceLink.score.is_not(None),
                SourceLink.status.in_(["accepted", "rejected"]),
            )
        )
    ).all()
    measured = [
        {
            "key": "duplicates_meaning",
            "name": "Posibles duplicados por significado",
            "where": "kos/knowledge/duplicates.py EMBED_MIN",
            **analyse(merges["meaning"][0], duplicates.EMBED_MIN, ai_closed=merges["meaning"][1]),
        },
        {
            "key": "duplicates_name",
            "name": "Posibles duplicados por nombre parecido",
            "where": "kos/knowledge/service.py scan_duplicates(min_similarity)",
            **analyse(merges["name"][0], 0.5, ai_closed=merges["name"][1]),
        },
        {
            "key": "duplicates_extraction",
            "name": "Dudas de la extracción («¿es el mismo concepto?»)",
            "where": "kos/knowledge/extraction.py LINK_CONFIDENCE",
            **analyse(
                merges["extraction"][0],
                extraction.LINK_CONFIDENCE,
                ai_closed=merges["extraction"][1],
            ),
        },
        {
            "key": "source_links",
            "name": "Enlaces propuestos entre fuentes",
            "where": "kos/analysis/ai_jobs.py LINK_MIN_SIMILARITY",
            **analyse(
                [(float(s), st == "accepted") for s, st in links], ai_jobs.LINK_MIN_SIMILARITY
            ),
        },
    ]
    unmeasured = [
        {
            "key": "search_semantic",
            "name": "Búsqueda por significado (puntuación mínima)",
            "where": "KOS_SEMANTIC_MIN_SCORE (config.py)",
            "threshold": get_settings().semantic_min_score,
        },
        {
            "key": "extraction_semantic",
            "name": "Extracción: candidatos por significado para enlazar un concepto",
            "where": "kos/knowledge/extraction.py SEMANTIC_MIN",
            "threshold": extraction.SEMANTIC_MIN,
        },
        {
            "key": "same_claim",
            "name": "Misma afirmación (consenso, cruces)",
            "where": "kos/analysis/crossing.py SAME_CLAIM",
            "threshold": crossing.SAME_CLAIM,
        },
        {
            "key": "confirm_similarity",
            "name": "Comprobación frente a estudios: misma afirmación",
            "where": "kos/analysis/reports.py CONFIRM_SIMILARITY",
            "threshold": reports.CONFIRM_SIMILARITY,
        },
        {
            "key": "similar_passage",
            "name": "Pasajes parecidos («Ver también»)",
            "where": "kos/analysis/crossing.py SIMILAR_PASSAGE",
            "threshold": crossing.SIMILAR_PASSAGE,
        },
    ]
    for u in unmeasured:
        u["verdict"] = "sin decisiones registradas: compruébalo a mano (docs/CALIBRATION.md)"
    return measured + unmeasured


async def costs(db: AsyncSession) -> list[dict[str, Any]]:
    """Per AI task: what runs cost, and for jobs with an estimate, real vs estimated."""
    per_task = (
        await db.execute(
            select(
                AIRun.task,
                func.count(),
                func.sum(AIRun.cost_usd),
                func.avg(AIRun.input_tokens),
                func.avg(AIRun.output_tokens),
            )
            .where(AIRun.status == "completed")
            .group_by(AIRun.task)
        )
    ).all()
    by_task: dict[str, dict[str, Any]] = {
        task: {
            "task": task,
            "runs": n,
            "cost_usd": float(total or 0),
            "avg_input_tokens": int(avg_in or 0),
            "avg_output_tokens": int(avg_out or 0),
            "jobs_with_estimate": 0,
            "estimated_usd": 0.0,
            "real_usd": 0.0,
            "ratio_median": None,
        }
        for task, n, total, avg_in, avg_out in per_task
    }
    jobs = (
        await db.execute(
            select(Job.id, Job.kind, Job.payload["estimate_usd"].astext).where(
                Job.payload.has_key("estimate_usd")  # noqa: W601 (JSONB operator)
            )
        )
    ).all()
    if jobs:
        spent: dict[uuid.UUID, tuple[str, Decimal]] = {}
        for job_id, task, cost in (
            await db.execute(
                select(AIRun.job_id, AIRun.task, func.sum(AIRun.cost_usd))
                .where(AIRun.job_id.in_([j[0] for j in jobs]))
                .group_by(AIRun.job_id, AIRun.task)
            )
        ).all():
            prev = spent.get(job_id)
            spent[job_id] = (task, (prev[1] if prev else Decimal(0)) + (cost or 0))
        ratios: dict[str, list[float]] = defaultdict(list)
        for job_id, _kind, est in jobs:
            if job_id not in spent:
                continue  # not run yet, or failed before calling the AI
            task, real = spent[job_id]
            row = by_task.setdefault(
                task,
                {
                    "task": task,
                    "runs": 0,
                    "cost_usd": 0.0,
                    "avg_input_tokens": 0,
                    "avg_output_tokens": 0,
                    "jobs_with_estimate": 0,
                    "estimated_usd": 0.0,
                    "real_usd": 0.0,
                    "ratio_median": None,
                },
            )
            e = float(est)
            row["jobs_with_estimate"] += 1
            row["estimated_usd"] += e
            row["real_usd"] += float(real)
            if e > 0:
                ratios[task].append(float(real) / e)
        for task, rs in ratios.items():
            by_task[task]["ratio_median"] = round(median(rs), 2)
    for row in by_task.values():
        r = row["ratio_median"]
        if r is None:
            row["verdict"] = "sin trabajos con estimación todavía"
        elif r > 1.25:
            row["verdict"] = f"cuesta {r:.1f} veces lo estimado: la estimación se queda corta"
        elif r < 0.5:
            row["verdict"] = f"cuesta {r:.1f} veces lo estimado: la estimación es muy prudente"
        else:
            row["verdict"] = "la estimación acierta"
        for k in ("cost_usd", "estimated_usd", "real_usd"):
            row[k] = round(row[k], 4)
    return sorted(by_task.values(), key=lambda r: -r["cost_usd"])


async def report(db: AsyncSession) -> dict[str, Any]:
    return {
        "min_decisions": MIN_DECISIONS,
        "thresholds": await thresholds(db),
        "costs": await costs(db),
    }
