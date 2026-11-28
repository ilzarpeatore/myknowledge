"use client";

import { useEffect, useState } from "react";
import { Header } from "@/components/Header";
import { SeeAlso } from "@/components/SeeAlso";
import { AuthorPicker } from "@/components/AuthorPicker";
import { ClaimFromFragment } from "@/components/ClaimFromFragment";
import type { Author } from "@/lib/authors";
import Link from "next/link";
import { api, ApiError } from "@/lib/api";
import { sourceHref, where } from "@/lib/knowledge";
import { loadSections, type Section } from "@/lib/sections";
import { loadDisciplines, ordered, type Discipline } from "@/lib/disciplines";
import { useMe } from "@/lib/useMe";

type Hit = {
  segment_id: string; source_id: string; version_id: string; source_title: string;
  mime: string; page: number | null; section: string | null; slide?: number | null; t_ms?: number | null; snippet: string;
  match: "keyword" | "semantic" | "both";
};
type Mode = "hybrid" | "keyword" | "semantic";
type Mark = { id: string; page: number; text: string | null; comment: string | null; source_id: string; version_id: string; source_title: string };
const KINDS: [string, string][] = [["", "Todos los tipos"], ["document", "Documentos"], ["video", "Vídeos"], ["audio", "Audios"], ["note", "Apuntes"]];
const MATCH: Record<Hit["match"], string> = {
  keyword: "por palabras", semantic: "por significado", both: "palabras y significado",
};

/** Render a snippet whose matches are wrapped in \x02 … \x03, without using HTML. */
function Snippet({ text }: { text: string }) {
  const parts = text.split(/(\x02[^\x03]*\x03)/);
  return (
    <p style={{ margin: "6px 0 0" }}>
      {parts.map((p, i) =>
        p.startsWith("\x02") ? <mark key={i}>{p.slice(1, -1)}</mark> : <span key={i}>{p}</span>,
      )}
    </p>
  );
}

function sourceLink(h: Hit) {
  return sourceHref(h);
}

export default function SearchPage() {
  const user = useMe();
  const [q, setQ] = useState("");
  const [mode, setMode] = useState<Mode>("hybrid");
  const [section, setSection] = useState("");
  const [sections, setSections] = useState<Section[]>([]);
  useEffect(() => { loadSections().then(setSections).catch(() => {}); }, []);
  const [branch, setBranch] = useState("");
  const [branches, setBranches] = useState<Discipline[]>([]);
  useEffect(() => { loadDisciplines().then(setBranches).catch(() => {}); }, []);
  const [open, setOpen] = useState<string | null>(null);  // result making a claim
  const [done, setDone] = useState<Record<string, string>>({});
  const [author, setAuthor] = useState<Author | null>(null);
  const [kind, setKind] = useState("");
  const [marks, setMarks] = useState<Mark[]>([]);
  const [hits, setHits] = useState<Hit[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!q.trim()) return;
    try {
      const params = { q: q.trim(), mode, ...(section ? { section } : {}), ...(branch ? { discipline: branch } : {}),
        ...(author?.id ? { author: author.id } : {}), ...(kind ? { kind } : {}) };
      const [h, m] = await Promise.all([
        api<Hit[]>(`/api/search?${new URLSearchParams(params)}`),
        api<{ items: Mark[] }>(`/api/annotations?${new URLSearchParams({ q: q.trim(), limit: "5" })}`).catch(() => ({ items: [] as Mark[] })),
      ]);
      setHits(h); setMarks(m.items); setOpen(null);
      setError(null);
    } catch (err) {
      setError(
        err instanceof ApiError && err.status === 503
          ? "La búsqueda por significado no está disponible (falta el modelo local)."
          : "No se pudo buscar.",
      );
    }
  }

  return (
    <main>
      <Header user={user} />
      <h1>Buscar en las fuentes</h1>
      <form className="row" onSubmit={submit} style={{ flexWrap: "wrap" }}>
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="p. ej. proximidad al fallo" autoFocus />
        <select value={section} onChange={(e) => setSection(e.target.value)} aria-label="Sección" style={{ maxWidth: 180 }}>
          <option value="">Todas las secciones</option>
          {sections.map((s) => <option key={s.key} value={s.key}>{s.name}</option>)}
        </select>
        <select value={branch} onChange={(e) => setBranch(e.target.value)} aria-label="Rama" style={{ maxWidth: 200 }}>
          <option value="">Todas las ramas</option>
          {ordered(branches).map(({ d, depth }) => <option key={d.id} value={d.id}>{"\u00a0\u00a0".repeat(depth)}{d.name}</option>)}
        </select>
        <select value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Tipo de fuente" style={{ maxWidth: 170 }}>
          {KINDS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
        </select>
        <div style={{ minWidth: 200, maxWidth: 260 }}>
          <AuthorPicker single value={author ? [author] : []} onChange={(v) => setAuthor(v.find((a) => a.id) ?? null)} placeholder="De un autor…" />
        </div>
        <select value={mode} onChange={(e) => setMode(e.target.value as Mode)} aria-label="Modo de búsqueda">
          <option value="hybrid">Combinada</option>
          <option value="keyword">Por palabras</option>
          <option value="semantic">Por significado</option>
        </select>
        <button className="primary">Buscar</button>
      </form>
      <p className="muted">
        «Combinada» une coincidencias por palabras (admite comillas y «-palabra») y por significado (encuentra
        sinónimos y textos en otro idioma). Los resultados solo «por significado» son aproximados.
      </p>
      {error && <p className="error">{error}</p>}
      {marks.length > 0 && (
        <div className="card" style={{ marginTop: 10 }}>
          <strong>En tus subrayados</strong> <Link href={`/highlights`} className="muted" style={{ fontSize: "0.85rem" }}>ver todos</Link>
          <ul className="plain-list">
            {marks.map((m) => (
              <li key={`${m.version_id}:${m.id}`}>
                <a href={`/read/${m.source_id}?${new URLSearchParams({ v: m.version_id, page: String(m.page), ...(m.text ? { q: m.text.slice(0, 400) } : {}) })}`}>{m.source_title} · p. {m.page}</a>
                {m.text && <span> «{m.text}»</span>}{m.comment && <span className="muted"> — {m.comment}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
      {hits && hits.length === 0 && <p className="muted">Sin resultados.</p>}
      {hits?.map((h) => (
        <div className="card" key={h.segment_id} style={{ marginTop: 10 }}>
          <div className="row">
            <a href={sourceLink(h)} target="_blank" rel="noopener"><strong>{h.source_title}</strong></a>
            <span className="muted">
              <span className="badge" style={{ marginRight: 6 }}>{MATCH[h.match]}</span>
              {where(h).replace(/^, /, "")}
            </span>
          </div>
          <Snippet text={h.snippet} />
          {done[h.segment_id] ? <p className="ok" style={{ margin: "6px 0 0" }}>{done[h.segment_id]}</p>
            : <button style={{ marginTop: 6 }} onClick={() => setOpen(open === h.segment_id ? null : h.segment_id)}>{open === h.segment_id ? "Cerrar" : "+ Crear afirmación con este fragmento"}</button>}
          {open === h.segment_id && <ClaimFromFragment segmentId={h.segment_id} onDone={(msg) => { setDone({ ...done, [h.segment_id]: msg }); setOpen(null); }} />}
          <SeeAlso segmentId={h.segment_id} />
        </div>
      ))}
    </main>
  );
}
