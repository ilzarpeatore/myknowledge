"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Header } from "@/components/Header";
import { LinkProposalCard } from "@/components/LinkProposalCard";
import type { LinkProposal } from "@/lib/analysis";
import { api, ApiError } from "@/lib/api";
import { sourceHref, where } from "@/lib/knowledge";
import { useMe } from "@/lib/useMe";

type Verdict = { verdict: string; reason: string; keep?: string; relation?: string; stage?: number };
type Task = { id: string; kind: string; payload: Record<string, string | number>; created_at: string };
const aiOf = (t: { payload: Task["payload"] }) => (t.payload as unknown as { ai?: Verdict }).ai;
type Dups = { same: number; confirming: number; unjudged: number; rejected_by_ai: number; running: number; usd: number | null };
type Rejected = { id: string; payload: Task["payload"]; note: string };
type ClaimInfo = {
  id: string; text: string; entities: { slug: string; name: string }[];
  provenance?: { label: string; person?: string; publication?: { title: string; year: number | null } };
  evidence?: { quote: string; segment_id: string; source_id: string; source_title: string; version_id: string; mime: string; page: number | null; slide?: number | null; t_ms?: number | null; section?: string | null }[];
};
type Tab = "all" | "entity_merge" | "contradiction" | "relationship" | "links";
const TAB_LABEL: Record<Tab, string> = { all: "Todo", entity_merge: "Duplicados", contradiction: "Contradicciones", relationship: "Relaciones", links: "Enlaces entre fuentes" };

function ClaimQuote({ c }: { c: ClaimInfo | null | undefined }) {
  if (!c) return <em className="muted">(esta afirmación ya no existe)</em>;
  const ev = c.evidence?.[0];
  const who = c.provenance ? c.provenance.label + (c.provenance.publication ? `: ${c.provenance.publication.title}${c.provenance.publication.year ? ` (${c.provenance.publication.year})` : ""}` : c.provenance.person ? `: ${c.provenance.person}` : "") : "";
  return (
    <>
      <strong>{c.text}</strong> {c.entities.map((e) => <Link key={e.slug} className="badge" href={`/concepts/${e.slug}`}>{e.name}</Link>)}
      <div className="muted" style={{ fontSize: "0.85rem" }}>
        {who}{ev && <> · «{ev.quote.length > 220 ? ev.quote.slice(0, 220) + "…" : ev.quote}» — <a href={sourceHref(ev)} target="_blank" rel="noopener">{ev.source_title}{where({ page: ev.page, slide: ev.slide ?? null, t_ms: ev.t_ms ?? null, section: ev.section ?? null }, false)}</a></>}
      </div>
    </>
  );
}

export default function ReviewPage() {
  const user = useMe();
  const [tasks, setTasks] = useState<Task[]>([]);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [claims, setClaims] = useState<Record<string, ClaimInfo | null>>({});
  const [links, setLinks] = useState<LinkProposal[]>([]);
  const [dups, setDups] = useState<Dups | null>(null);
  const [tab, setTab] = useState<Tab>("all");
  const [sel, setSel] = useState<Set<string>>(new Set());
  const [rejected, setRejected] = useState<Rejected[] | null>(null);
  const load = useCallback(async () => {
    const ts = (await api<Task[]>("/api/review-tasks")).filter((t) => t.kind !== "source_link");
    // the pairs the AI confirms as duplicates first, then the ones it has not judged
    const rank = (t: Task) => t.kind !== "entity_merge" ? 2 : aiOf(t)?.verdict === "same" ? 0 : aiOf(t) ? 1.5 : 1;
    setTasks([...ts].sort((a, b) => rank(a) - rank(b)));
    setDups(await api<Dups>("/api/concepts/duplicates"));
    setLinks(await api<LinkProposal[]>("/api/source-links?status=proposed"));
    const ids = ts.filter((t) => t.kind === "contradiction").flatMap((t) => [String(t.payload.claim_a_id), String(t.payload.claim_b_id)]);
    // one missing claim must not hide the others
    const entries = await Promise.all([...new Set(ids)].map(async (i) => [i, await api<ClaimInfo>(`/api/claims/${i}`).catch(() => null)] as const));
    setClaims(Object.fromEntries(entries));
  }, []);
  useEffect(() => { if (user) load(); }, [user, load]);

  async function resolve(t: Task, action: string, keep?: string) {
    try {
      await api(`/api/review-tasks/${t.id}/resolve`, { method: "POST", body: JSON.stringify({ action, keep_entity_id: keep }) });
      setMsg({ ok: true, text: "Hecho." }); load();
    } catch (err) { setMsg({ ok: false, text: err instanceof ApiError ? err.message : "Error." }); }
  }
  // several at once: discard (or reject) any kind; accept relationships and links
  async function bulk(action: "accept" | "reject") {
    let ok = 0;
    for (const id of sel) {
      try {
        const lk = links.find((x) => x.id === id);
        if (lk) { await api(`/api/source-links/${id}`, { method: "PATCH", body: JSON.stringify({ status: action === "accept" ? "accepted" : "rejected" }) }); ok++; continue; }
        const t = tasks.find((x) => x.id === id);
        if (!t) continue;
        if (t.kind === "contradiction") {
          await api(`/api/contradictions/${t.payload.contradiction_id}`, { method: "PATCH", body: JSON.stringify({ status: "dismissed" }) });
        } else if (t.kind === "entity_merge") {
          await api(`/api/review-tasks/${t.id}/resolve`, { method: "POST", body: JSON.stringify({ action: "reject" }) });
        } else {
          await api(`/api/review-tasks/${t.id}/resolve`, { method: "POST", body: JSON.stringify({ action }) });
        }
        ok++;
      } catch { /* counted below */ }
    }
    setMsg({ ok: ok === sel.size, text: `${ok} de ${sel.size} resuelto(s).` });
    setSel(new Set());
    try { sessionStorage.removeItem("kos.reviewCount"); } catch {}
    load();
  }
  // keyboard: j/k move, a accepts, d discards, c «diferencia de contexto», 1/2 keep A/B
  // in a duplicate, x selects; «?» shows the keys
  const [focus, setFocus] = useState(0);
  const [keysHelp, setKeysHelp] = useState(false);
  const visible: { id: string; kind: string }[] = [
    ...(tab === "all" || tab === "links" ? links.map((l) => ({ id: l.id, kind: "link" })) : []),
    ...tasks.filter((t) => tab === "all" || t.kind === tab).map((t) => ({ id: t.id, kind: t.kind })),
  ];
  async function decideKey(id: string, key: string) {
    const lk = links.find((l) => l.id === id);
    const t = tasks.find((x) => x.id === id);
    try {
      if (lk && (key === "a" || key === "d")) {
        await api(`/api/source-links/${id}`, { method: "PATCH", body: JSON.stringify({ status: key === "a" ? "accepted" : "rejected" }) });
      } else if (t?.kind === "contradiction" && ["a", "c", "d"].includes(key)) {
        await api(`/api/contradictions/${t.payload.contradiction_id}`, { method: "PATCH", body: JSON.stringify({ status: key === "a" ? "real" : key === "c" ? "context_difference" : "dismissed" }) });
      } else if (t?.kind === "entity_merge" && ["1", "2", "d"].includes(key)) {
        await api(`/api/review-tasks/${t.id}/resolve`, { method: "POST", body: JSON.stringify(key === "d" ? { action: "reject" } : { action: "accept", keep_entity_id: String(t.payload[key === "1" ? "entity_a" : "entity_b"]) }) });
      } else if (t && (key === "a" || key === "d")) {
        await api(`/api/review-tasks/${t.id}/resolve`, { method: "POST", body: JSON.stringify({ action: key === "a" ? "accept" : "reject" }) });
      } else return;
      setMsg({ ok: true, text: "Hecho." });
      try { sessionStorage.removeItem("kos.reviewCount"); } catch {}
      load();
    } catch (err) { setMsg({ ok: false, text: err instanceof ApiError ? err.message : "Error." }); }
  }
  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey || (e.target as HTMLElement)?.closest("input, textarea, select")) return;
      const k = e.key.toLowerCase();
      if (k === "?") { setKeysHelp((h) => !h); return; }
      if (!visible.length) return;
      const i = Math.min(focus, visible.length - 1);
      if (k === "j" || k === "arrowdown") { e.preventDefault(); setFocus(Math.min(i + 1, visible.length - 1)); }
      else if (k === "k" || k === "arrowup") { e.preventDefault(); setFocus(Math.max(i - 1, 0)); }
      else if (k === "x") toggleSel(visible[i].id);
      else if (["a", "d", "c", "1", "2"].includes(k)) decideKey(visible[i].id, k);
    };
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  });  // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {  // keep the focused card in view
    document.getElementById(`rv-${visible[Math.min(focus, visible.length - 1)]?.id}`)?.scrollIntoView({ block: "nearest" });
  }, [focus]);  // eslint-disable-line react-hooks/exhaustive-deps
  const focusedId = visible[Math.min(focus, Math.max(visible.length - 1, 0))]?.id;

  const toggleSel = (id: string) => setSel((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });

  async function scan() {
    try {
      await api("/api/concepts/duplicates/scan", { method: "POST" });
      setMsg({ ok: true, text: "Buscando duplicados por nombre y por significado; la IA juzga cada pareja. Tarda unos minutos." });
      load();
    } catch (err) { setMsg({ ok: false, text: err instanceof ApiError ? err.message : "Error." }); }
  }
  useEffect(() => {
    if (!dups?.running) return;
    const t = setInterval(load, 8000);
    return () => clearInterval(t);
  }, [dups?.running, load]);
  async function showRejected() {
    setRejected(rejected ? null : await api<Rejected[]>("/api/concepts/duplicates/rejected"));
  }
  async function reopen(id: string) {
    await api(`/api/concepts/duplicates/${id}/reopen`, { method: "POST" });
    setRejected((r) => r?.filter((x) => x.id !== id) ?? null);
    load();
  }

  return (
    <main>
      <Header user={user} />
      <div className="row"><h1>Revisión</h1><button onClick={scan} disabled={Boolean(dups?.running)}>Buscar duplicados (con IA)</button></div>
      <p className="muted">Nada se fusiona ni se da por verificado sin tu decisión. Las parejas que rechaces no se vuelven a proponer.</p>
      {dups && (
        <p className="muted" style={{ fontSize: "0.9rem" }}>
          Duplicados: <strong>{dups.same}</strong> que la IA cree que son el mismo concepto (arriba){dups.confirming > 0 && <> · {dups.confirming} pendientes de una segunda opinión</>} · {dups.unjudged} sin juzgar todavía
          {dups.running > 0 && <> · <em>la IA está revisando ({dups.running} lote(s) en cola)</em></>}
          {dups.unjudged > 0 && !dups.running && <> · «Buscar duplicados» los juzga ({dups.usd != null && dups.usd < 0.01 ? "menos de 1 céntimo" : `unos ${Math.ceil((dups.usd ?? 0) * 100)} céntimos`})</>}
          {dups.rejected_by_ai > 0 && <> · {dups.rejected_by_ai} descartados por la IA <button style={{ fontSize: "0.75rem", padding: "0 6px" }} onClick={showRejected}>{rejected ? "ocultar" : "ver"}</button></>}
        </p>
      )}
      {rejected && (
        <div className="card" style={{ marginBottom: 12 }}>
          <strong>Parejas que la IA ha dado por distintas</strong> <span className="muted">(si alguna sí es el mismo concepto, «Reabrir» la devuelve a la lista)</span>
          {rejected.length === 0 ? <p className="muted">Ninguna.</p> : (
            <ul style={{ marginBottom: 0 }}>
              {rejected.map((r) => (
                <li key={r.id}>{r.payload.name_a} · {r.payload.name_b} <span className="muted">— {r.note.replace(/^IA: /, "")}</span>{" "}
                  <button style={{ fontSize: "0.75rem", padding: "0 6px" }} onClick={() => reopen(r.id)}>Reabrir</button></li>
              ))}
            </ul>
          )}
        </div>
      )}
      {msg && <p className={msg.ok ? "ok" : "error"}>{msg.text}</p>}
      {(() => {
        const n: Record<Tab, number> = {
          all: tasks.length + links.length, links: links.length,
          entity_merge: tasks.filter((t) => t.kind === "entity_merge").length,
          contradiction: tasks.filter((t) => t.kind === "contradiction").length,
          relationship: tasks.filter((t) => t.kind === "relationship").length,
        };
        return (
          <div className="row" style={{ justifyContent: "flex-start", gap: 6, marginBottom: 10 }} role="tablist">
            {(Object.keys(TAB_LABEL) as Tab[]).filter((k) => k === "all" || n[k] > 0).map((k) => (
              <button key={k} className={tab === k ? "primary" : ""} onClick={() => { setTab(k); setSel(new Set()); }}>{TAB_LABEL[k]} ({n[k]})</button>
            ))}
          </div>
        );
      })()}
      {sel.size > 0 && (
        <div className="card row" style={{ justifyContent: "flex-start", gap: 8, marginBottom: 10 }}>
          <strong>{sel.size} seleccionada(s):</strong>
          {[...sel].every((id) => links.some((l) => l.id === id) || tasks.find((t) => t.id === id)?.kind === "relationship") &&
            <button onClick={() => bulk("accept")}>Aceptar</button>}
          <button onClick={() => { if (confirm(`¿Descartar ${sel.size}? Los duplicados quedan como «son distintos».`)) bulk("reject"); }}>Descartar</button>
          <button className="link" onClick={() => setSel(new Set())}>Quitar selección</button>
        </div>
      )}
      {tasks.length === 0 && links.length === 0 && <p className="muted">No hay nada pendiente de revisar.</p>}
      <p className="muted" style={{ fontSize: "0.85rem", margin: "0 0 8px" }}>
        Teclado: <kbd>j</kbd>/<kbd>k</kbd> moverse · <kbd>a</kbd> aceptar · <kbd>d</kbd> descartar · <kbd>x</kbd> seleccionar · <button className="link" onClick={() => setKeysHelp(!keysHelp)}>más</button>
        {keysHelp && <> · en contradicciones <kbd>a</kbd> es «contradicción real» y <kbd>c</kbd> «diferencia de contexto» · en duplicados <kbd>1</kbd>/<kbd>2</kbd> conserva el primero/segundo y <kbd>d</kbd> «son distintos»</>}
      </p>
      {(tab === "all" || tab === "links") && links.map((lk) => (
        <div key={lk.id} id={`rv-${lk.id}`} className={`sel-wrap${focusedId === lk.id ? " focused" : ""}`}>
          <input type="checkbox" aria-label="Seleccionar" checked={sel.has(lk.id)} onChange={() => toggleSel(lk.id)} />
          <LinkProposalCard lk={lk} onDone={load} onMsg={(ok, text) => setMsg({ ok, text })} />
        </div>
      ))}
      {tasks.filter((t) => tab === "all" || t.kind === tab).map((t) => (
        <div className={`sel-wrap${focusedId === t.id ? " focused" : ""}`} id={`rv-${t.id}`} key={t.id}>
        <input type="checkbox" aria-label="Seleccionar" checked={sel.has(t.id)} onChange={() => toggleSel(t.id)} />
        <div className="card" style={{ marginBottom: 8 }}>
          {t.kind === "entity_merge" ? (<>
            <strong>¿Son el mismo concepto?</strong> <span className="muted">({t.payload.found_by === "meaning" ? "significado parecido" : "nombre parecido"}, {Math.round(Number(t.payload.score) * 100)} %)</span>
            {aiOf(t) && (
              <p style={{ margin: "6px 0" }} className={aiOf(t)?.verdict === "same" ? "ok" : "muted"}>
                {aiOf(t)?.verdict === "same" ? ((aiOf(t)?.stage ?? 1) >= 2 ? "La IA cree que sí (confirmado por un segundo modelo)" : "La IA cree que sí (falta la segunda opinión)") : "La IA cree que no"}: {aiOf(t)?.reason}
              </p>
            )}
            <p>
              <Link href={`/concepts/${t.payload.entity_a}`} target="_blank">{t.payload.name_a}</Link>
              {" · "}
              <Link href={`/concepts/${t.payload.entity_b}`} target="_blank">{t.payload.name_b}</Link>
            </p>
            <div className="row" style={{ justifyContent: "flex-start" }}>
              {(["entity_a", "entity_b"] as const).map((k) => (
                <button key={k} className={aiOf(t)?.keep === t.payload[k] ? "primary" : undefined}
                  onClick={() => resolve(t, "accept", String(t.payload[k]))}>
                  Sí, conservar «{k === "entity_a" ? t.payload.name_a : t.payload.name_b}»
                </button>
              ))}
              <button onClick={() => resolve(t, "reject")}>No, son distintos</button>
            </div>
          </>) : t.kind === "relationship" ? (<>
            <strong>Relación propuesta</strong>
            {t.payload.label ? (() => {
              const p = t.payload as unknown as { from?: { slug: string; name: string }; to?: { slug: string; name: string }; label: string; description?: string; conditions?: string };
              return (<>
                <p style={{ margin: "6px 0" }}>{p.from && <Link href={`/concepts/${p.from.slug}`}>{p.from.name}</Link>} <em>{p.label}</em> {p.to && <Link href={`/concepts/${p.to.slug}`}>{p.to.name}</Link>}</p>
                {p.description && <p className="muted" style={{ margin: "4px 0" }}>{p.description}</p>}
                {p.conditions && <p className="muted" style={{ margin: "4px 0" }}>Condiciones: {p.conditions}</p>}
              </>);
            })() : <p className="muted">Ábrela desde la ficha del concepto para ver su evidencia.</p>}
            <div className="row" style={{ justifyContent: "flex-start" }}>
              <button onClick={() => resolve(t, "accept")}>Verificar</button>
              <button onClick={() => resolve(t, "reject")}>Rechazar</button>
            </div>
          </>) : t.kind === "contradiction" ? (<>
            <strong>Posible contradicción (propuesta por IA)</strong>
            {[t.payload.claim_a_id, t.payload.claim_b_id].map((cid, i) => {
              const c = claims[String(cid)];
              return <div key={i} style={{ margin: "6px 0" }}>{i === 1 && <div className="muted">frente a</div>}<ClaimQuote c={c} /></div>;
            })}
            {t.payload.analysis && <p className="muted">{String(t.payload.analysis)}</p>}
            <div className="row" style={{ justifyContent: "flex-start" }}>
              {([["real", "Es una contradicción real"], ["context_difference", "Es una diferencia de contexto"], ["dismissed", "Descartar"]] as const).map(([s, label]) => (
                <button key={s} onClick={async () => {
                  try { await api(`/api/contradictions/${t.payload.contradiction_id}`, { method: "PATCH", body: JSON.stringify({ status: s }) }); setMsg({ ok: true, text: "Hecho." }); load(); }
                  catch (err) { setMsg({ ok: false, text: err instanceof ApiError ? err.message : "Error." }); }
                }}>{label}</button>
              ))}
            </div>
          </>) : (<>
            <strong>{t.kind}</strong> <button onClick={() => resolve(t, "dismiss")}>Descartar</button>
          </>)}
        </div>
        </div>
      ))}
    </main>
  );
}
