"use client";

import { useState } from "react";
import { api, ApiError } from "@/lib/api";

type Bucket = { from: number; to: number; accepted: number; rejected: number };
type Threshold = {
  key: string; name: string; where: string; threshold: number; verdict: string;
  decisions?: number; ai_closed?: number; suggestion?: number | null; buckets?: Bucket[];
};
type Cost = {
  task: string; runs: number; cost_usd: number; avg_input_tokens: number; avg_output_tokens: number;
  jobs_with_estimate: number; estimated_usd: number; real_usd: number; ratio_median: number | null; verdict: string;
};
type Report = { min_decisions: number; thresholds: Threshold[]; costs: Cost[] };

/** Thresholds measured against the user's own decisions, and real vs estimated cost. */
export function Calibration({ taskName }: { taskName: (t: string) => string }) {
  const [r, setR] = useState<Report | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const load = () => api<Report>("/api/ai/calibration").then(setR).catch((e) => setErr(e instanceof ApiError ? e.message : "Error."));

  return (
    <details style={{ marginTop: 16 }} onToggle={(e) => { if ((e.target as HTMLDetailsElement).open && !r) load(); }}>
      <summary><strong>Calibración</strong> <span className="muted" style={{ fontSize: "0.85rem" }}>(¿están bien puestos los umbrales y las estimaciones de coste para tu material?)</span></summary>
      {err && <p className="error">{err}</p>}
      {!r ? !err && <p className="muted">Calculando…</p> : (<>
        <p className="muted">
          Se mide con <strong>tus</strong> decisiones en Revisión (las que cierra la IA se cuentan aparte). Una sugerencia
          necesita al menos {r.min_decisions} decisiones. Nada se cambia solo: es un informe.
        </p>
        <div className="card table-wrap">
          <table>
            <thead><tr><th>Umbral</th><th>Valor</th><th>Tus decisiones</th><th>Qué dice</th></tr></thead>
            <tbody>
              {r.thresholds.map((t) => (
                <tr key={t.key}>
                  <td>{t.name}<br /><span className="muted" style={{ fontSize: "0.75rem" }}>{t.where}</span></td>
                  <td>{t.threshold}{t.suggestion != null && <> → <strong>{t.suggestion}</strong></>}</td>
                  <td>
                    {t.decisions == null ? "—" : <>{t.decisions}{t.ai_closed ? <span className="muted"> (+{t.ai_closed} de la IA)</span> : null}</>}
                    {t.buckets && t.buckets.length > 0 && (
                      <div className="muted" style={{ fontSize: "0.75rem" }}>
                        {t.buckets.map((b) => <div key={b.from}>{b.from.toFixed(2)}–{b.to.toFixed(2)}: sí {b.accepted} · no {b.rejected}</div>)}
                      </div>
                    )}
                  </td>
                  <td>{t.verdict}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <h3>Coste real frente al estimado</h3>
        <div className="card table-wrap">
          {r.costs.length === 0 ? <p className="muted">Todavía no hay llamadas.</p> : (
            <table>
              <thead><tr><th>Tarea</th><th>Llamadas</th><th>Tokens medios</th><th>Estimado / real</th><th>Qué dice</th></tr></thead>
              <tbody>
                {r.costs.map((c) => (
                  <tr key={c.task}>
                    <td>{taskName(c.task)}</td>
                    <td>{c.runs} ({c.cost_usd.toFixed(4)} $)</td>
                    <td>{c.avg_input_tokens} / {c.avg_output_tokens}</td>
                    <td>{c.jobs_with_estimate ? <>{c.estimated_usd.toFixed(4)} $ / {c.real_usd.toFixed(4)} $ <span className="muted">({c.jobs_with_estimate} trabajo(s))</span></> : "—"}</td>
                    <td>{c.verdict}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
        <button onClick={() => { setR(null); load(); }}>Recalcular</button>
      </>)}
    </details>
  );
}
