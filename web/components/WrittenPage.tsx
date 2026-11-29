"use client";

import { Fragment, useCallback, useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { sourceHref, where } from "@/lib/knowledge";

type Citation = {
  segment_id: string; quote: string; source_id: string; source_title: string; version_id: string;
  mime: string; page?: number | null; slide?: number | null; t_ms?: number | null;
};
type Rev = {
  id: string; body: string; citations: Citation[]; claims: number; origin: "user" | "ai" | "mcp";
  status: string; note: string | null; edited: boolean; created_at: string; decided_at: string | null;
};
type Overview = {
  current: Rev | null; proposals: Rev[]; history: Rev[]; claims: number; new_claims: number;
  can_generate: boolean; min_claims: number; generating: string | null; failed: string | null;
};
type Estimate = { claims: number; fragments: number; cost_usd: number | null; model: string | null };

const ORIGIN: Record<Rev["origin"], string> = { user: "escrita por ti", ai: "redactada por la IA", mcp: "propuesta por Claude (MCP)" };

/** «## » headings, paragraphs and [n] marks linking to the n-th citation. */
function Body({ rev, prefix }: { rev: Rev; prefix: string }) {
  const blocks = rev.body.split(/\n{2,}/);
  const mark = (text: string) => text.split(/(\[\d+\])/).map((part, i) => {
    const m = part.match(/^\[(\d+)\]$/);
    if (!m) return <Fragment key={i}>{part}</Fragment>;
    const c = rev.citations[Number(m[1]) - 1];
    return c ? <sup key={i}><a href={`#${prefix}-c${m[1]}`} title={`«${c.quote}» — ${c.source_title}`}>[{m[1]}]</a></sup> : <Fragment key={i}>{part}</Fragment>;
  });
  return (
    <div>
      {blocks.map((b, i) => b.startsWith("## ")
        ? <h3 key={i} style={{ marginBottom: 4 }}>{b.slice(3)}</h3>
        : <p key={i} style={{ whiteSpace: "pre-wrap", margin: "6px 0", ...(/\[\d+\]/.test(b) || rev.origin === "user" ? {} : { background: "var(--warn-bg, #fff4d6)" }) }}
            title={/\[\d+\]/.test(b) || rev.origin === "user" ? undefined : "Sin cita: compruébalo"}>{mark(b)}</p>)}
      {rev.citations.length > 0 && (
        <ol style={{ fontSize: "0.85rem", paddingLeft: 22 }}>
          {rev.citations.map((c, i) => (
            <li key={i} id={`${prefix}-c${i + 1}`}>
              «{c.quote}» — <a href={sourceHref({ ...c, page: c.page ?? null })} target="_blank" rel="noreferrer">{c.source_title}{where({ page: c.page ?? null, slide: c.slide ?? null, t_ms: c.t_ms ?? null }, false)}</a>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

/** A written page: what the library says about its subject, every paragraph cited.
 *  The same machinery serves a concept and a course module; only the base path and the
 *  noun change (`/api/entities/<id>/page`, `/api/modules/<id>/page`). */
export function WrittenPage({ base, subject }: { base: string; subject: "concepto" | "módulo" }) {
  const [o, setO] = useState<Overview | null>(null);
  const [est, setEst] = useState<Estimate | null>(null);
  const [editing, setEditing] = useState<{ body: string; base?: string; proposal?: string } | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const load = useCallback(() => api<Overview>(base).then(setO).catch(() => {}), [base]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (!o?.generating) return;
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [o?.generating, load]);

  async function act(fn: () => Promise<unknown>, ok: string) {
    try { await fn(); setMsg({ ok: true, text: ok }); setEditing(null); setEst(null); await load(); }
    catch (e) { setMsg({ ok: false, text: e instanceof ApiError ? e.message : "Error." }); }
  }
  const post = (path: string, body?: object) => api(`${base}${path}`, { method: "POST", body: JSON.stringify(body ?? {}) });

  if (!o) return null;
  const cur = o.current;
  return (
    <section className="card" style={{ marginBottom: 12 }}>
      <div className="row" style={{ alignItems: "baseline" }}>
        <h2 style={{ margin: 0 }}>Página del {subject}</h2>
        <div className="row" style={{ gap: 8 }}>
          <button onClick={() => setEditing({ body: cur?.body ?? "", base: cur?.id })}>{cur ? "Editar" : "Escribirla yo"}</button>
          <button disabled={!!o.generating || !o.can_generate}
            title={o.can_generate ? `La IA la redacta con las afirmaciones del ${subject} y sus fragmentos; queda como propuesta` : `Hacen falta al menos ${o.min_claims} afirmaciones`}
            onClick={() => api<Estimate>(`${base}/estimate`).then(setEst).catch(() => setMsg({ ok: false, text: "No se pudo calcular el coste." }))}>
            {o.generating ? "Redactando…" : "Redactar con IA"}
          </button>
        </div>
      </div>
      {est && (
        <p className="row" style={{ justifyContent: "flex-start", gap: 8 }}>
          <span>Con {est.claims} afirmación(es) y {est.fragments} fragmento(s){est.cost_usd != null ? `: unos ${est.cost_usd.toFixed(3)} $ como mucho` : ""}.</span>
          <button onClick={() => act(() => post("/generate"), "La IA está redactando la página: aparecerá como propuesta en un minuto.")}>Redactar</button>
          <button onClick={() => setEst(null)}>Cancelar</button>
        </p>
      )}
      {msg && <p className={msg.ok ? "ok" : "error"}>{msg.text}</p>}
      {o.failed && !o.generating && <p className="error">La última redacción falló: {o.failed}</p>}

      {cur ? (
        <div style={{ marginTop: 8 }}>
          {o.new_claims > 0 && <p className="muted">El {subject} tiene {o.new_claims} afirmación(es) nueva(s) desde que se escribió esta página.</p>}
          <Body rev={cur} prefix="pg" />
          <span className="muted" style={{ fontSize: "0.85rem" }}>{ORIGIN[cur.origin]}{cur.edited ? " · editada por ti" : ""} · desde el {new Date(cur.decided_at ?? cur.created_at).toLocaleDateString("es-ES")}</span>
        </div>
      ) : !editing && (
        <p className="muted">
          Todavía no hay página. Es un texto que explica el {subject} con lo que dicen tus fuentes, cada párrafo con su cita.
          {o.can_generate ? " Pide una propuesta a la IA o escríbela tú." : ` Cuando tenga al menos ${o.min_claims} afirmaciones podrás pedírsela a la IA; mientras, puedes escribirla tú.`}
        </p>
      )}

      {editing && (
        <div className="card" style={{ marginTop: 8 }}>
          <label>Texto («## » para un apartado; [1], [2]… son las citas: puedes moverlas o borrarlas, se renumeran al guardar)
            <textarea rows={16} value={editing.body} maxLength={40000} onChange={(e) => setEditing({ ...editing, body: e.target.value })} />
          </label>
          <div className="row" style={{ justifyContent: "flex-start", gap: 8 }}>
            <button disabled={!editing.body.trim()} onClick={() => editing.proposal
              ? act(() => post(`/${editing.proposal}/accept`, { body: editing.body }), "Propuesta aceptada con tus cambios.")
              : act(() => api(base, { method: "PUT", body: JSON.stringify({ body: editing.body, base_id: editing.base ?? null }) }), "Página guardada.")}>
              {editing.proposal ? "Aceptar con estos cambios" : "Guardar página"}
            </button>
            <button onClick={() => setEditing(null)}>Cancelar</button>
          </div>
        </div>
      )}

      {o.proposals.map((p) => (
        <div key={p.id} className="card" style={{ marginTop: 10 }}>
          <strong>Propuesta por revisar</strong> <span className="muted" style={{ fontSize: "0.85rem" }}>({ORIGIN[p.origin]}, con {p.claims} afirmación(es))</span>
          {p.note && <p className="muted" style={{ fontSize: "0.85rem" }}>Nota: {p.note}</p>}
          <Body rev={p} prefix={`p${p.id.slice(0, 6)}`} />
          <div className="row" style={{ justifyContent: "flex-start", gap: 8 }}>
            <button onClick={() => act(() => post(`/${p.id}/accept`), `Propuesta aceptada: es la página del ${subject}.`)}>Aceptar</button>
            <button onClick={() => setEditing({ body: p.body, proposal: p.id })}>Editar y aceptar</button>
            <button onClick={() => act(() => post(`/${p.id}/reject`), "Propuesta descartada.")}>Descartar</button>
          </div>
        </div>
      ))}

      {o.history.length > 0 && (
        <details style={{ marginTop: 10 }}>
          <summary className="muted">Versiones anteriores ({o.history.length})</summary>
          {o.history.map((h) => (
            <details key={h.id} style={{ margin: "6px 0" }}>
              <summary>{ORIGIN[h.origin]} · sustituida el {h.decided_at ? new Date(h.decided_at).toLocaleDateString("es-ES") : "?"}</summary>
              <Body rev={h} prefix={`h${h.id.slice(0, 6)}`} />
              <button onClick={() => act(() => post(`/${h.id}/accept`), "Versión anterior recuperada.")}>Recuperar esta versión</button>
            </details>
          ))}
        </details>
      )}
    </section>
  );
}
