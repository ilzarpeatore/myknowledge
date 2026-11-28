"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { Header } from "@/components/Header";
import { api } from "@/lib/api";
import { sourceHref, where } from "@/lib/knowledge";
import { RATINGS, type CardT } from "@/lib/study";
import { loadDisciplines, ordered, type Discipline } from "@/lib/disciplines";
import { useMe } from "@/lib/useMe";

type Summary = { due_now: number; due_tomorrow: number; active: number; proposed: number; reviewed_today: number; forecast?: number[]; streak?: number; new_today?: number; new_per_day?: number };
const DAY = ["hoy", "mañana"];
type Gap = { id: string; name: string; slug: string; reasons: string[]; kind?: string; claims?: number; sources?: number; cards?: number };
type Report = { concepts: number; library_gaps: Gap[]; learning_gaps: Gap[]; not_studied: Gap[]; thresholds: Record<string, number> };

function Study() {
  const user = useMe();
  const course = useSearchParams().get("course");
  const [tab, setTab] = useState<"review" | "proposed" | "gaps">(course ? "gaps" : "review");
  const [sum, setSum] = useState<Summary | null>(null);
  const [queue, setQueue] = useState<CardT[]>([]);
  const [shown, setShown] = useState(false);
  const [proposed, setProposed] = useState<CardT[]>([]);
  const [report, setReport] = useState<Report | null>(null);
  const started = useRef(Date.now());
  const [branches, setBranches] = useState<Discipline[]>([]);
  const [branch, setBranch] = useState("");
  // the daily limit and today's count live on the server: the same on every device
  const [newPerDay, setNewPerDay] = useState<number | null>(null);
  const saveLimit = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => { loadDisciplines().then(setBranches).catch(() => {}); }, []);
  useEffect(() => { if (sum?.new_per_day != null && newPerDay === null) setNewPerDay(sum.new_per_day); }, [sum, newPerDay]);
  const newDone = sum?.new_today ?? 0;

  const load = useCallback(async () => {
    setSum(await api<Summary>("/api/study/summary"));
    setQueue(await api<CardT[]>(`/api/study/due?limit=200${branch ? `&discipline_id=${branch}` : ""}`));
    setProposed(await api<CardT[]>("/api/flashcards?status_filter=proposed"));
  }, [branch]);
  useEffect(() => { if (user) load().catch(() => {}); }, [user, load]);
  useEffect(() => {
    if (user && tab === "gaps") api<Report>(`/api/study/gaps${course ? `?course_id=${course}` : ""}`).then(setReport).catch(() => {});
  }, [user, tab, course]);

  // reviews first in due order; new cards (never reviewed) up to the daily limit
  const newLeft = Math.max(0, (newPerDay ?? 20) - newDone);
  const session = (() => { let n = 0; return queue.filter((c) => c.reps > 0 || n++ < newLeft); })();
  const card = session[0];
  useEffect(() => { setShown(false); started.current = Date.now(); }, [card?.id]);

  async function rate(r: number) {
    if (!card) return;
    await api(`/api/flashcards/${card.id}/review`, { method: "POST", body: JSON.stringify({ rating: r, duration_ms: Date.now() - started.current }) });
    setQueue(queue.filter((c) => c.id !== card.id));
    setSum(await api<Summary>("/api/study/summary"));
  }
  // keyboard: space or enter shows the answer; 1-4 rate it
  useEffect(() => {
    if (tab !== "review" || !card) return;
    const on = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement)?.closest("input, textarea, select")) return;
      if (!shown && (e.key === " " || e.key === "Enter")) { e.preventDefault(); setShown(true); }
      else if (shown && ["1", "2", "3", "4"].includes(e.key)) { e.preventDefault(); rate(Number(e.key)); }
    };
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  });  // eslint-disable-line react-hooks/exhaustive-deps

  async function decide(id: string, status: string) {
    await api(`/api/flashcards/${id}`, { method: "PATCH", body: JSON.stringify({ status }) });
    load();
  }

  return (
    <main>
      <Header user={user} />
      <h1>Estudiar</h1>
      {sum && (
        <p className="muted">
          {sum.due_now} por repasar ahora · {sum.reviewed_today} repasadas hoy · {sum.active} tarjetas activas
          {sum.streak ? ` · racha de ${sum.streak} día(s)` : ""}
          {sum.proposed > 0 && ` · ${sum.proposed} propuesta(s) de la IA por revisar`}
          {sum.forecast && <><br />Próximos días: {sum.forecast.map((n, i) => `${DAY[i] ?? `+${i}`} ${n}`).join(" · ")}</>}
        </p>
      )}
      <div className="row" style={{ justifyContent: "flex-start", gap: 6 }}>
        {([["review", "Repasar"], ["proposed", `Propuestas (${proposed.length})`], ["gaps", "Lagunas"]] as const).map(([k, l]) => (
          <button key={k} className={tab === k ? "primary" : ""} onClick={() => setTab(k)}>{l}</button>
        ))}
      </div>

      {tab === "review" && (
        <div className="row" style={{ justifyContent: "flex-start", gap: 8, marginTop: 12 }}>
          <select value={branch} onChange={(e) => setBranch(e.target.value)} style={{ maxWidth: 260 }} aria-label="Qué repasar">
            <option value="">Repasar todo</option>
            {ordered(branches).map(({ d, depth }) => <option key={d.id} value={d.id}>{"\u00a0\u00a0".repeat(depth)}{d.name}</option>)}
          </select>
          <label className="muted" style={{ margin: 0 }}>Nuevas al día{" "}
            <input type="number" min={0} max={500} value={newPerDay ?? ""} style={{ width: 70 }}
              onChange={(e) => {
                const n = Math.min(500, Math.max(0, Number(e.target.value) || 0)); setNewPerDay(n);
                if (saveLimit.current) clearTimeout(saveLimit.current);
                saveLimit.current = setTimeout(() => api("/api/study/settings", { method: "PUT", body: JSON.stringify({ new_per_day: n }) }).catch(() => {}), 600);
              }} />
          </label>
          <span className="muted" style={{ fontSize: "0.85rem" }}>{newDone} nueva(s) hoy.
</span>
          <span className="muted" style={{ fontSize: "0.85rem" }}>Teclado: espacio muestra la respuesta; 1-4 la puntúa.</span>
        </div>
      )}
      {tab === "review" && (
        <div className="card" style={{ marginTop: 12, minHeight: 220 }}>
          {!card ? (
            <p className="muted">No hay tarjetas pendientes{branch ? " en esta rama" : ""}.{" "}
              {queue.length > session.length ? `Hay ${queue.length - session.length} nueva(s) más: sube el límite de nuevas al día si quieres seguir. ` : ""}
              {sum && sum.due_tomorrow > 0 ? `Mañana tocarán ${sum.due_tomorrow}.` : "Crea tarjetas desde la ficha de un concepto o desde tus subrayados."}</p>
          ) : (
            <>
              <div className="muted" style={{ fontSize: "0.85rem" }}>
                <Link href={`/concepts/${card.entity.slug}`}>{card.entity.name}</Link> · quedan {session.length}{card.reps === 0 ? " · nueva" : ""}
              </div>
              <h2 style={{ marginTop: 6 }}>{card.front}</h2>
              {!shown ? (
                <button className="primary" onClick={() => setShown(true)}>Mostrar respuesta</button>
              ) : (
                <>
                  <p style={{ fontSize: "1.1rem" }}>{card.back}</p>
                  {card.quote && card.reference && (
                    <blockquote style={{ margin: "6px 0", paddingLeft: 10, borderLeft: "3px solid var(--border)" }}>
                      «{card.quote}»
                      <div className="muted" style={{ fontSize: "0.85rem" }}>
                        <a href={sourceHref({ ...card.reference, quote: card.quote })} target="_blank" rel="noopener">Ver en el documento: {card.reference.source_title}{where(card.reference)}</a>
                      </div>
                    </blockquote>
                  )}
                  <div className="row" style={{ justifyContent: "flex-start", gap: 6, marginTop: 10 }}>
                    {RATINGS.map(([r, l]) => (
                      <button key={r} onClick={() => rate(r)} className={r === 3 ? "primary" : ""}>
                        {l}<div style={{ fontSize: "0.75rem", opacity: 0.8 }}>{card.preview?.[String(r)]}</div>
                      </button>
                    ))}
                  </div>
                </>
              )}
            </>
          )}
        </div>
      )}

      {tab === "proposed" && (
        <div className="card" style={{ marginTop: 12 }}>
          {proposed.length === 0 ? <p className="muted">No hay propuestas.</p> : (
            <>
              <div className="row" style={{ justifyContent: "flex-start" }}>
                <button onClick={async () => { for (const c of proposed) await api(`/api/flashcards/${c.id}`, { method: "PATCH", body: JSON.stringify({ status: "active" }) }); load(); }}>Aceptar todas</button>
              </div>
              {proposed.map((c) => (
                <div key={c.id} style={{ borderBottom: "1px solid var(--border)", padding: "8px 0" }}>
                  <div className="muted" style={{ fontSize: "0.85rem" }}><Link href={`/concepts/${c.entity.slug}`}>{c.entity.name}</Link></div>
                  <strong>{c.front}</strong>
                  <div>{c.back}</div>
                  {c.quote && c.reference && <div className="muted" style={{ fontSize: "0.85rem" }}>«{c.quote}» — <a href={sourceHref(c.reference)} target="_blank" rel="noopener">{c.reference.source_title}{where(c.reference)}</a></div>}
                  <div className="row" style={{ justifyContent: "flex-start", gap: 6, marginTop: 4 }}>
                    <button onClick={() => decide(c.id, "active")}>Aceptar</button>
                    <button onClick={() => decide(c.id, "archived")}>Descartar</button>
                  </div>
                </div>
              ))}
            </>
          )}
        </div>
      )}

      {tab === "gaps" && report && (
        <>
          <p className="muted">
            {course ? "Conceptos de este curso" : "Todos los conceptos"}: {report.concepts}. Se separa lo que <strong>falta en tu biblioteca</strong> de lo que <strong>te cuesta a ti</strong>; un concepto puede estar en las dos listas.
          </p>
          <div className="grid" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))" }}>
            <GapList title="Tu biblioteca no lo cubre bien" hint={`Sin afirmaciones con fuente, menos de ${report.thresholds.min_sources} fuentes o menos de ${report.thresholds.min_claims} afirmaciones. Solución: añadir o procesar materiales.`} items={report.library_gaps} />
            <GapList title="Te cuesta recordarlo" hint={`Aciertos < ${report.thresholds.low_accuracy * 100} % en cuestionarios, «otra vez» ≥ ${report.thresholds.high_again * 100} % de los repasos, recuerdo < ${report.thresholds.low_recall * 100} % u olvidos repetidos. Solución: repasar.`} items={report.learning_gaps} />
          </div>
          {report.not_studied.length > 0 && (
            <div className="card" style={{ marginTop: 12 }}>
              <strong>Aún sin estudiar</strong> <span className="muted">(tienen fuentes pero no los has repasado ni preguntado)</span>
              <p>{report.not_studied.map((g, i) => <span key={g.id}>{i ? ", " : ""}<Link href={`/concepts/${g.slug}`}>{g.name}</Link></span>)}</p>
            </div>
          )}
        </>
      )}
    </main>
  );
}

function GapList({ title, hint, items }: { title: string; hint: string; items: Gap[] }) {
  return (
    <div className="card">
      <h3 style={{ marginTop: 0 }}>{title} ({items.length})</h3>
      <p className="muted" style={{ fontSize: "0.85rem" }}>{hint}</p>
      {items.length === 0 ? <p className="muted">Nada que señalar.</p> : items.map((g) => (
        <div key={g.id} style={{ padding: "4px 0" }}>
          <Link href={`/concepts/${g.slug}`}>{g.name}</Link>{g.kind && <span className="badge"> {g.kind}</span>}
          <div className="muted" style={{ fontSize: "0.85rem" }}>{g.reasons.join(" · ")}</div>
        </div>
      ))}
    </div>
  );
}

export default function StudyPage() {
  return <Suspense><Study /></Suspense>;
}
