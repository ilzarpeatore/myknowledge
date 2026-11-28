"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { ordered, type Discipline } from "@/lib/disciplines";

type Estimate = {
  concepts: number; calls: number; input_tokens: number; output_tokens: number;
  model: string | null; cost_usd: number | null; note: string;
};
type Overview = {
  without_definition_total: number;
  selected: { id: string; slug: string; name: string }[];
  estimate: Estimate;
  jobs: { pending: number; processing: number; failed: number; completed: number };
  max_per_run: number;
};

const money = (usd: number | null) =>
  usd == null ? "coste desconocido" : usd < 0.01 ? "menos de 1 céntimo" : `unos ${Math.ceil(usd * 100)} céntimos`;

/** Ask for a definition of every concept of a branch that has none, seeing the cost
 *  first. Each one arrives as a proposal to accept, edit or discard. */
export function DefinitionsBatch({ branches, branch }: { branches: Discipline[]; branch?: string }) {
  const [pick, setPick] = useState(branch ?? "");
  const [out, setOut] = useState<Overview | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const load = useCallback(async () => {
    const p = new URLSearchParams();
    if (pick) p.set("discipline_id", pick);
    setOut(await api<Overview>(`/api/entities/definitions/batch?${p}`).catch(() => null));
  }, [pick]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { if (branch !== undefined) setPick(branch); }, [branch]);
  // while definitions are being generated, look again every few seconds
  useEffect(() => {
    const running = (out?.jobs.pending ?? 0) + (out?.jobs.processing ?? 0);
    if (!running) return;
    const t = setTimeout(load, 6000);
    return () => clearTimeout(t);
  }, [out?.jobs.pending, out?.jobs.processing, load]);

  async function start() {
    if (!out) return;
    const ask =
      `¿Pedir una definición a la IA para ${out.selected.length} concepto(s)?` +
      ` Coste estimado: ${money(out.estimate.cost_usd)}. Cada una llega como propuesta.`;
    if (!confirm(ask)) return;
    setBusy(true); setMsg(null);
    try {
      const r = await api<{ queued: number }>("/api/entities/definitions/batch", {
        method: "POST",
        body: JSON.stringify(pick ? { discipline_id: pick } : {}),
      });
      setMsg({ ok: true, text: `${r.queued} definición(es) en cola. Llegarán como propuestas en cada concepto.` });
      await load();
    } catch (e) {
      setMsg({ ok: false, text: e instanceof ApiError ? e.message : "No se pudo lanzar." });
    } finally { setBusy(false); }
  }

  if (!out || (out.without_definition_total === 0 && !out.jobs.pending && !out.jobs.processing)) return null;
  const running = out.jobs.pending + out.jobs.processing;
  const tree = ordered(branches);
  return (
    <div className="card" style={{ marginBottom: 12 }}>
      <p style={{ marginTop: 0 }}>
        <strong>{out.without_definition_total} concepto(s) sin definición.</strong> La IA puede
        redactarlas a partir de tu biblioteca, con citas comprobadas literalmente; cada una llega
        como propuesta para aceptar, editar o descartar.
      </p>
      <div className="row" style={{ justifyContent: "flex-start", gap: 8 }}>
        <select value={pick} onChange={(e) => setPick(e.target.value)} style={{ maxWidth: 240 }} aria-label="Rama">
          <option value="">Todas las ramas</option>
          {tree.map(({ d, depth }) => (
            <option key={d.id} value={d.id}>{" ".repeat(depth * 2)}{d.name}</option>
          ))}
        </select>
        <button className="primary" disabled={busy || !out.selected.length} onClick={start}>
          Generar {out.selected.length} definición(es)
        </button>
        <span className="muted" style={{ fontSize: "0.85rem" }}>
          {out.selected.length === 0
            ? "No queda ninguno sin definición en esta rama (o ya tienen una propuesta esperando)."
            : `${money(out.estimate.cost_usd)} · ${out.estimate.calls} llamada(s) a ${out.estimate.model ?? "la IA"} · hasta ${out.max_per_run} por tanda`}
        </span>
      </div>
      {running > 0 && (
        <p className="muted" style={{ marginBottom: 0 }}>
          Generando: {out.jobs.processing} en curso y {out.jobs.pending} en cola. La lista se
          actualiza sola; las propuestas aparecen en la ficha de cada concepto.
        </p>
      )}
      {out.jobs.failed > 0 && (
        <p className="muted" style={{ marginBottom: 0 }}>
          {out.jobs.failed} han fallado (mira <Link href="/system">Sistema</Link> para ver por qué).
        </p>
      )}
      {out.selected.length > 0 && (
        <p className="muted" style={{ fontSize: "0.85rem", marginBottom: 0 }}>
          Primeros: {out.selected.slice(0, 8).map((c) => c.name).join(", ")}
          {out.selected.length > 8 ? "…" : ""}
        </p>
      )}
      {msg && <p className={msg.ok ? "ok" : "error"} style={{ marginBottom: 0 }}>{msg.text}</p>}
    </div>
  );
}
