"use client";

import Link from "next/link";
import { useState } from "react";
import { ContactMissing } from "@/components/ContactEmail";
import { api, ApiError } from "@/lib/api";

type Result = {
  source: string;
  external_id: string;
  title: string;
  authors: string[];
  year: number | null;
  journal: string | null;
  doi: string | null;
  abstract: string | null;
  url: string | null;
  record_type: string | null;
  pdf_url: string | null;
  citations: number | null;
  publication_id: string | null;
};
type Imported = {
  publication_id: string;
  created: boolean;
  new_authors: string[];
  references_linked: number;
  title: string;
  pdf: { source_id: string; title: string; duplicate: boolean } | null;
  pdf_error: string | null;
};

const SOURCES = [
  { key: "pubmed", label: "PubMed" },
  { key: "semantic_scholar", label: "Semantic Scholar" },
];

/** Search a study without leaving the app (PubMed, Semantic Scholar), bring in its
 *  record and, when the article is open access, its PDF. Only the words typed are
 *  sent; nothing is saved until you add it. */
export function StudySearch({ onAdded }: { onAdded?: () => void }) {
  const [q, setQ] = useState("");
  const [source, setSource] = useState("pubmed");
  const [items, setItems] = useState<Result[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [withPdf, setWithPdf] = useState(true);
  const [msg, setMsg] = useState<{ ok: boolean; text: string; id?: string; sourceId?: string } | null>(null);

  async function search(e: React.FormEvent) {
    e.preventDefault();
    if (q.trim().length < 3) return;
    setBusy(true); setMsg(null); setItems(null);
    try {
      const r = await api<{ items: Result[] }>(
        `/api/registries/search?${new URLSearchParams({ q: q.trim(), source, limit: "10" })}`,
      );
      setItems(r.items);
      if (!r.items.length) setMsg({ ok: false, text: "Sin resultados." });
    } catch (e2) {
      setMsg({ ok: false, text: e2 instanceof ApiError ? e2.message : "No se pudo buscar." });
    } finally { setBusy(false); }
  }

  async function add(it: Result) {
    setBusy(true); setMsg(null);
    try {
      const r = await api<Imported>("/api/registries/import", {
        method: "POST",
        body: JSON.stringify({ source: it.source, external_id: it.external_id, download_pdf: withPdf }),
      });
      const bits = [
        r.created ? `Añadido «${r.title}»` : `«${r.title}» ya estaba en Estudios`,
        r.new_authors.length ? `${r.new_authors.length} autor(es) nuevo(s)` : null,
        r.references_linked ? `${r.references_linked} referencia(s) enlazada(s)` : null,
        r.pdf ? (r.pdf.duplicate ? "el PDF ya estaba en la biblioteca" : "PDF descargado") : null,
        r.pdf_error ? `sin PDF: ${r.pdf_error}` : null,
      ].filter(Boolean);
      setMsg({ ok: true, text: `${bits.join(" · ")}.`, id: r.publication_id, sourceId: r.pdf?.source_id });
      setItems((prev) =>
        prev
          ? prev.map((x) =>
              x.external_id === it.external_id ? { ...x, publication_id: r.publication_id } : x,
            )
          : prev,
      );
      onAdded?.();
    } catch (e) {
      setMsg({ ok: false, text: e instanceof ApiError ? e.message : "No se pudo añadir." });
    } finally { setBusy(false); }
  }

  return (
    <div className="card">
      <h3 style={{ marginTop: 0 }}>Buscar un estudio</h3>
      <form className="row" style={{ gap: 6, justifyContent: "flex-start" }} onSubmit={search}>
        <input
          placeholder="Palabras del título, autor, tema…"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          minLength={3}
          required
          style={{ maxWidth: 320 }}
        />
        <select value={source} onChange={(e) => setSource(e.target.value)}>
          {SOURCES.map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
        </select>
        <button disabled={busy}>Buscar</button>
      </form>
      <label style={{ display: "flex", gap: 6, alignItems: "center", marginTop: 8 }}>
        <input type="checkbox" checked={withPdf} onChange={(e) => setWithPdf(e.target.checked)} style={{ width: "auto" }} />
        Descargar el PDF cuando sea de acceso abierto
      </label>
      <p className="muted" style={{ fontSize: "0.85rem" }}>
        Se envían solo las palabras que escribes. El PDF se busca con Unpaywall o con el
        enlace que da el buscador.
      </p>
      <ContactMissing what="Buscar la copia gratuita con Unpaywall" />
      {msg && (
        <p className={msg.ok ? "ok" : "error"}>
          {msg.text}{" "}
          {msg.id && <Link href={`/studies/${msg.id}`}>abrir la ficha</Link>}
          {msg.sourceId && <> · <Link href={`/sources/${msg.sourceId}`}>abrir el PDF</Link></>}
        </p>
      )}
      {items?.map((it) => (
        <div key={`${it.source}:${it.external_id}`} style={{ padding: "8px 0", borderTop: "1px solid var(--border)" }}>
          <strong>{it.title}</strong>
          <div className="muted" style={{ fontSize: "0.85rem" }}>
            {[
              it.authors.slice(0, 4).join("; ") + (it.authors.length > 4 ? " et al." : ""),
              it.journal,
              it.year,
              it.citations != null ? `${it.citations} citas` : null,
            ].filter(Boolean).join(" · ")}
          </div>
          {it.abstract && (
            <details style={{ marginTop: 4 }}>
              <summary className="muted" style={{ fontSize: "0.85rem" }}>resumen</summary>
              <p style={{ fontSize: "0.9rem" }}>{it.abstract.slice(0, 1200)}</p>
            </details>
          )}
          <div className="row" style={{ justifyContent: "flex-start", gap: 8, marginTop: 4, fontSize: "0.85rem" }}>
            {it.publication_id ? (
              <span className="badge">ya en Estudios · <Link href={`/studies/${it.publication_id}`}>abrir</Link></span>
            ) : (
              <button disabled={busy} onClick={() => add(it)}>Añadir a Estudios</button>
            )}
            {it.pdf_url && <span className="badge">acceso abierto</span>}
            {it.doi && <span className="muted">{it.doi}</span>}
            {it.url && <a href={it.url} target="_blank" rel="noopener noreferrer">ver en el buscador</a>}
          </div>
        </div>
      ))}
    </div>
  );
}
