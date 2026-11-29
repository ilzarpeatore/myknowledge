"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { money } from "@/lib/chapters";

type Concept = { id: string; slug: string; name: string; claims: number; lessons: string[] };
type LessonRow = { id: string; title: string; concepts: number; claims: number };
type MaterialRow = {
  source_id: string; title: string; kind: string; lesson_id: string | null;
  text_status: string; extraction: string; usd: number | null; pending: boolean;
};
type Knowledge = {
  scope: "lesson" | "module" | "course";
  id: string; title: string;
  course: { id: string; title: string } | null;
  concepts: Concept[];
  claims: number;
  lessons: LessonRow[];
  materials: { total: number; text_ready: number; extracted: number; pending: number; usd: number | null; items: MaterialRow[] };
};

const SHOWN = 15;
const EXTRACTION: Record<string, string> = { none: "sin extraer", running: "extrayendo…", stopped: "a medias", completed: "extraído" };
const TEXT_STATUS: Record<string, string> = { uploaded: "en cola", processing: "procesando…", failed: "falló" };

/** What a lesson, a module or a course knows: the concepts its materials' claims cite.
 *  Reading it is a query over the same claims, so it costs nothing and is always up to
 *  date; the only thing that costs is extracting the knowledge of a material that has
 *  none, which is the per-source job, queued here for every material at once. */
export function ScopeKnowledge({ scope, id }: { scope: "lesson" | "module" | "course"; id: string }) {
  const [k, setK] = useState<Knowledge | null>(null);
  const [all, setAll] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  // Costing means reading the fragments of every material: fine for a lesson or a
  // module, 98 queries for a course. There it is asked for.
  const [costed, setCosted] = useState(scope !== "course");

  const load = useCallback(
    () => api<Knowledge>(`/api/${scope}s/${id}/knowledge?estimate=${costed}`).then(setK).catch(() => {}),
    [scope, id, costed],
  );
  useEffect(() => { load(); }, [load]);

  // While something is being extracted, the numbers keep moving.
  useEffect(() => {
    if (!k?.materials.items.some((m) => m.extraction === "running")) return;
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [k, load]);

  async function extract() {
    setBusy(true); setMsg(null);
    try {
      const r = await api<{ started: { title: string }[]; skipped: { title: string; why: string }[]; usd: number }>(
        `/api/${scope}s/${id}/knowledge-extraction`, { method: "POST" },
      );
      setMsg(r.started.length === 0
        ? { ok: false, text: `No había nada que extraer: ${r.skipped.map((s) => s.why).join(", ") || "sin materiales"}.` }
        : { ok: true, text: `${r.started.length} material(es) en cola, ${money(r.usd)} estimados.` });
      await load();
    } catch (e) {
      setMsg({ ok: false, text: e instanceof ApiError ? e.message : "Error." });
    } finally { setBusy(false); }
  }

  if (!k) return <p className="muted" style={{ fontSize: "0.85rem" }}>Cargando el conocimiento…</p>;
  const m = k.materials;
  const shown = all ? k.concepts : k.concepts.slice(0, SHOWN);
  const waiting = m.total - m.text_ready;

  return (
    <div style={{ marginTop: 10 }}>
      <p className="muted" style={{ fontSize: "0.85rem", margin: "0 0 4px" }}>
        <strong style={{ color: "var(--fg)" }}>{k.concepts.length} concepto(s) · {k.claims} afirmación(es)</strong>
        {" "}· {m.extracted}/{m.total} materiales extraídos
        {waiting > 0 && ` · ${waiting} sin texto todavía`}
      </p>

      {k.concepts.length === 0 ? (
        <p className="muted" style={{ fontSize: "0.85rem", marginTop: 0 }}>
          Todavía no hay conocimiento aquí. Sale de las afirmaciones que citan sus materiales:
          primero se transcribe o se lee el material, luego se extrae.
        </p>
      ) : (
        <div className="toc" style={{ marginBottom: 8 }}>
          {shown.map((x) => (
            <Link key={x.id} href={`/concepts/${x.slug}`} title={`${x.claims} afirmación(es)${x.lessons.length > 1 ? ` · en ${x.lessons.length} lecciones` : ""}`}>
              {x.name} <span className="muted">({x.claims})</span>
            </Link>
          ))}
          {k.concepts.length > SHOWN && (
            <button onClick={() => setAll(!all)} style={{ padding: 0, border: 0, background: "none", color: "var(--accent)", cursor: "pointer" }}>
              {all ? "ver menos" : `ver los ${k.concepts.length - SHOWN} restantes`}
            </button>
          )}
        </div>
      )}

      {scope !== "lesson" && k.lessons.some((l) => l.claims > 0) && (
        <details style={{ marginBottom: 8 }}>
          <summary className="muted" style={{ cursor: "pointer", fontSize: "0.85rem" }}>
            Por lección ({k.lessons.filter((l) => l.claims > 0).length} con conocimiento)
          </summary>
          <table><tbody>
            {k.lessons.map((l) => (
              <tr key={l.id}>
                <td><Link href={`/learning/lessons/${l.id}`}>{l.title}</Link></td>
                <td className="muted" style={{ whiteSpace: "nowrap" }}>{l.concepts} concepto(s) · {l.claims} afirmación(es)</td>
              </tr>
            ))}
          </tbody></table>
        </details>
      )}

      {m.pending > 0 ? (
        <p style={{ margin: 0 }}>
          <button onClick={extract} disabled={busy}>
            {busy ? "Encolando…" : `Extraer el conocimiento de ${m.pending} material(es)`}
          </button>{" "}
          {costed ? (
            <span className="muted" style={{ fontSize: "0.85rem" }}>
              {m.usd == null ? "coste sin estimar" : `${money(m.usd)} estimados`}
            </span>
          ) : (
            <button onClick={() => setCosted(true)} style={{ padding: 0, border: 0, background: "none", color: "var(--accent)", cursor: "pointer" }}>
              calcular el coste
            </button>
          )}
        </p>
      ) : m.total > 0 && waiting === 0 && (
        <p className="muted" style={{ fontSize: "0.85rem", margin: 0 }}>Todo el material está extraído.</p>
      )}

      {m.items.some((x) => x.text_status !== "ready" || x.extraction !== "completed") && (
        <details style={{ marginTop: 6 }}>
          <summary className="muted" style={{ cursor: "pointer", fontSize: "0.85rem" }}>Ver el estado de cada material</summary>
          <table><tbody>
            {m.items.map((x) => (
              <tr key={x.source_id}>
                <td><Link href={`/sources/${x.source_id}`}>{x.title}</Link></td>
                <td className="muted" style={{ whiteSpace: "nowrap" }}>
                  {TEXT_STATUS[x.text_status] ?? "texto listo"} · {EXTRACTION[x.extraction] ?? x.extraction}
                </td>
              </tr>
            ))}
          </tbody></table>
        </details>
      )}

      {msg && <p className={msg.ok ? "ok" : "error"} style={{ fontSize: "0.85rem" }}>{msg.text}</p>}
    </div>
  );
}
