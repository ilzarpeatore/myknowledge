"use client";

import Link from "next/link";
import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { ExtractKnowledge } from "@/components/ExtractKnowledge";
import { Header } from "@/components/Header";
import { SourceEdit } from "@/components/SourceEdit";
import { StudyLink } from "@/components/StudyLink";
import { api, ApiError } from "@/lib/api";
import { clock, sourceHref } from "@/lib/knowledge";
import { loadSections, type Section } from "@/lib/sections";
import { loadDisciplines, ordered, type Discipline } from "@/lib/disciplines";
import { BranchPicker } from "@/components/BranchPicker";
import { AuthorPicker } from "@/components/AuthorPicker";
import { type Author, toRefs } from "@/lib/authors";
import { useMe } from "@/lib/useMe";

type Version = {
  id: string; original_filename: string | null; mime: string; size_bytes: number;
  page_count: number | null; extractor: string | null;
  extraction_info: { pages_without_text?: number[]; ocr_pages?: number[]; tables?: number; fallback_from?: string; slides?: number; duration_ms?: number; sections?: number } | null;
};
type Source = {
  id: string; title: string; status: string; authors_text: string | null; publication_id: string | null;
  url: string | null; error: string | null; kind: string; sections: string[]; disciplines: { id: string; name: string }[];
  authors?: { id: string; name: string; role: string | null }[];
  concepts?: number | null;
  created_at: string; versions: Version[];
};
type UploadResult = { name: string; ok: boolean; message: string };

const STATUS: Record<string, string> = {
  uploaded: "Pendiente de procesar", processing: "Procesando", ready: "Listo",
  failed: "Error", archived: "Archivado",
};
const TYPE: Record<string, string> = {
  "application/pdf": "PDF", "text/markdown": "Markdown", "text/plain": "Texto",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "Word",
  "application/vnd.openxmlformats-officedocument.presentationml.presentation": "PowerPoint",
  "application/epub+zip": "EPUB", "text/vtt": "Subtítulos", "application/x-subrip": "Subtítulos",
  "audio/mpeg": "Audio", "audio/mp4": "Audio", "audio/wav": "Audio", "audio/ogg": "Audio", "audio/flac": "Audio",
  "video/mp4": "Vídeo", "video/webm": "Vídeo", "video/quicktime": "Vídeo", "video/x-matroska": "Vídeo", "video/x-msvideo": "Vídeo",
};

function details(v: Version | undefined) {
  const i = v?.extraction_info;
  if (!i) return "";
  const parts: string[] = [];
  if (i.tables) parts.push(`${i.tables} tabla${i.tables === 1 ? "" : "s"}`);
  if (i.ocr_pages?.length) parts.push(`OCR en ${i.ocr_pages.length} pág.`);
  if (i.slides) parts.push(`${i.slides} diapositivas`);
  if (i.duration_ms) parts.push(`${clock(i.duration_ms)} de ${i.sections ? "audio transcrito" : "subtítulos"}`);
  return parts.join(" · ");
}

function noText(v: Version | undefined) {
  return v?.extraction_info?.pages_without_text?.length ?? 0;
}

export default function LibraryPage() {
  const user = useMe();
  const [items, setItems] = useState<Source[]>([]);
  const [total, setTotal] = useState(0);
  const [q, setQ] = useState("");
  const [archived, setArchived] = useState(false);
  const [results, setResults] = useState<UploadResult[]>([]);
  const [yt, setYt] = useState("");
  const [busy, setBusy] = useState(false);
  const [over, setOver] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const [panel, setPanel] = useState<{ id: string; kind: "extract" | "study" | "edit" } | null>(null);
  const toggle = (id: string, kind: "extract" | "study" | "edit") =>
    setPanel(panel?.id === id && panel.kind === kind ? null : { id, kind });
  const [maxMb, setMaxMb] = useState<number | null>(null);
  const [sections, setSections] = useState<Section[]>([]);
  const [section, setSection] = useState<string>("");
  const [newSection, setNewSection] = useState("");
  const [branches, setBranches] = useState<Discipline[]>([]);
  const [uploadBranches, setUploadBranches] = useState<string[]>([]);
  const [branch, setBranch] = useState<string>("");
  const [uploadAuthors, setUploadAuthors] = useState<Author[]>([]);
  const [author, setAuthor] = useState<Author | null>(null);  // list filter
  const [sort, setSort] = useState("recent");
  const [sel, setSel] = useState<Set<string>>(new Set());
  const [addOpen, setAddOpen] = useState(false);
  const firstLoad = useRef(true);
  const loadBranches = useCallback(() => loadDisciplines().then(setBranches).catch(() => {}), []);
  useEffect(() => { if (user) loadBranches(); }, [user, loadBranches]);
  const loadSecs = useCallback(() => loadSections().then(setSections).catch(() => {}), []);
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const s = params.get("section");
    if (s) setSection(s);
    const a = params.get("author");
    if (a) api<{ id: string; name: string }>(`/api/persons/${a}`).then((p) => setAuthor({ id: p.id, name: p.name })).catch(() => {});
  }, []);
  useEffect(() => { if (user) loadSecs(); }, [user, loadSecs]);
  const secName = (k: string) => sections.find((s) => s.key === k)?.name ?? k;

  useEffect(() => {
    if (user) api<{ max_upload_mb: number }>("/api/status").then((s) => setMaxMb(s.max_upload_mb)).catch(() => {});
  }, [user]);

  const load = useCallback(async () => {
    const params = new URLSearchParams({ limit: "200" });
    if (q.trim()) params.set("q", q.trim());
    if (archived) params.set("status_filter", "archived");
    if (section) params.set("section", section);
    if (branch) params.set("discipline", branch);
    if (author?.id) params.set("author", author.id);
    if (sort !== "recent") params.set("sort", sort);
    try {
      const r = await api<{ items: Source[]; total: number }>(`/api/sources?${params}`);
      setItems(r.items); setTotal(r.total); setError(null);
      setSel((s) => new Set([...s].filter((id) => r.items.some((x) => x.id === id))));
      // an empty library opens «Añadir contenido» the first time
      if (firstLoad.current) { firstLoad.current = false; if (r.total === 0 && !q && !archived) setAddOpen(true); }
    } catch {
      setError("No se pudo cargar la biblioteca.");
    }
  }, [q, archived, section, branch, author, sort]);

  useEffect(() => { if (user) load(); }, [user, load]);

  // Refresh while something is being processed.
  const pending = items.some((s) => s.status === "uploaded" || s.status === "processing");
  useEffect(() => {
    if (!pending) return;
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [pending, load]);

  async function reprocess(s: Source) {
    await api(`/api/sources/${s.id}/reprocess`, { method: "POST" }).catch(() => undefined);
    load();
  }

  async function addYoutube(e: React.FormEvent) {
    e.preventDefault();
    try {
      const r = await api<{ source: Source; duplicate: boolean }>("/api/sources/youtube", { method: "POST", body: JSON.stringify({ url: yt, disciplines: uploadBranches, authors: toRefs(uploadAuthors) }) });
      setResults([{ name: "YouTube", ok: true, message: r.duplicate ? "ya estaba en la biblioteca" : "añadido; se está descargando" }]);
      setYt("");
      await load();
    } catch (err) {
      setResults([{ name: "YouTube", ok: false, message: err instanceof ApiError ? err.message : "error" }]);
    }
  }

  async function uploadFiles(files: FileList | File[]) {
    setBusy(true);
    const out: UploadResult[] = [];
    for (const file of Array.from(files)) {
      if (maxMb !== null && file.size > maxMb * 1024 * 1024) {
        out.push({ name: file.name, ok: false, message: `supera el límite de ${maxMb} MB` });
        setResults([...out]);
        continue;
      }
      const form = new FormData();
      form.append("file", file);
      if (section) form.append("section", section);
      uploadBranches.forEach((d) => form.append("disciplines", d));
      if (uploadAuthors.length) form.append("authors", JSON.stringify(toRefs(uploadAuthors)));
      try {
        const r = await api<{ source: Source; duplicate: boolean; restored: boolean }>("/api/sources", { method: "POST", body: form });
        out.push({
          name: file.name, ok: true,
          message: r.restored ? `original recuperado: «${r.source.title}» vuelve a tener su archivo` : r.duplicate ? `ya estaba en la biblioteca como «${r.source.title}»` : "añadido",
        });
      } catch (err) {
        out.push({ name: file.name, ok: false, message: err instanceof ApiError ? err.message : "error de red" });
      }
      setResults([...out]);
    }
    setBusy(false);
    if (input.current) input.current.value = "";
    load(); loadSecs();
  }

  async function remove(s: Source) {
    try {
      const p = await api<{ files: number; fragments: number; claims_deleted: number; claims_losing_a_quote: number; cards_deleted: number; references_mentions: number; concepts_archived?: number }>(`/api/sources/${s.id}/delete-preview`);
      const lines = [
        `Se eliminará «${s.title}» para siempre:`,
        `· ${p.files} archivo(s) y ${p.fragments} fragmento(s) de texto`,
        p.claims_deleted ? `· ${p.claims_deleted} afirmación(es) que solo se apoyan en esta fuente` : "",
        p.claims_losing_a_quote ? `· ${p.claims_losing_a_quote} afirmación(es) pierden una cita (se quedan con las demás)` : "",
        p.cards_deleted ? `· ${p.cards_deleted} tarjeta(s) de estudio` : "",
        p.references_mentions ? `· ${p.references_mentions} mención(es) de referencias` : "",
        p.concepts_archived ? `· ${p.concepts_archived} concepto(s) que la IA propuso desde esta fuente y se quedan vacíos pasan a archivados (se pueden recuperar)` : "",
        "Los conceptos que aceptaste se conservan. No se puede deshacer (salvo restaurando una copia de seguridad anterior).",
      ].filter(Boolean);
      if (!confirm(lines.join("\n"))) return;
      await api(`/api/sources/${s.id}`, { method: "DELETE" });
      setResults([{ name: s.title, ok: true, message: "eliminado definitivamente" }]);
    } catch (err) {
      setResults([{ name: s.title, ok: false, message: err instanceof ApiError ? err.message : "no se pudo eliminar" }]);
    }
    load(); loadSecs();
  }

  // several at once: archive, add to a section, add a branch
  async function bulk(kind: "archive" | "section" | "branch" | "author", value?: string, who?: Author) {
    const chosen = items.filter((x) => sel.has(x.id));
    let ok = 0;
    for (const s of chosen) {
      try {
        if (kind === "archive") await api(`/api/sources/${s.id}/archive`, { method: "POST" });
        else if (kind === "section" && value && !s.sections.includes(value))
          await api(`/api/sources/${s.id}/sections`, { method: "PUT", body: JSON.stringify({ sections: [...s.sections, value] }) });
        else if (kind === "author" && who && !(s.authors ?? []).some((a) => a.id && a.id === who.id))
          await api(`/api/sources/${s.id}/authors`, { method: "PUT", body: JSON.stringify({ authors: [...(s.authors ?? []).map((a) => ({ id: a.id })), who.id ? { id: who.id } : { name: who.name }] }) });
        else if (kind === "branch" && value && !(s.disciplines ?? []).some((d) => d.id === value))
          await api(`/api/sources/${s.id}/disciplines`, { method: "PUT", body: JSON.stringify({ discipline_ids: [...(s.disciplines ?? []).map((d) => d.id), value] }) });
        ok++;
      } catch { /* reported below */ }
    }
    setResults([{ name: `${ok} de ${chosen.length} fuente(s)`, ok: ok === chosen.length, message: kind === "archive" ? "archivadas" : "actualizadas" }]);
    setSel(new Set()); load(); loadSecs();
  }

  async function toggleArchive(s: Source) {
    await api(`/api/sources/${s.id}/${s.status === "archived" ? "restore" : "archive"}`, { method: "POST" });
    load();
  }

  return (
    <main>
      <Header user={user} />
      <h1>Biblioteca</h1>
      <div className="row" style={{ justifyContent: "flex-start", gap: 6, flexWrap: "wrap", marginBottom: 10 }} role="tablist" aria-label="Secciones">
        <button className={section === "" ? "primary" : ""} onClick={() => setSection("")}>Todo</button>
        {sections.map((s) => (
          <button key={s.key} className={section === s.key ? "primary" : ""} onClick={() => setSection(s.key)} title={s.description ?? ""}>
            {s.name} <span style={{ opacity: 0.7 }}>({s.count})</span>
          </button>
        ))}
        <form onSubmit={async (e) => { e.preventDefault(); if (!newSection.trim()) return; try { const r = await api<{ key: string }>("/api/sections", { method: "POST", body: JSON.stringify({ name: newSection }) }); setNewSection(""); await loadSecs(); setSection(r.key); } catch (x) { setError(x instanceof ApiError ? x.message : "No se pudo crear la sección."); } }}
          className="row" style={{ gap: 4 }}>
          <input placeholder="+ nueva sección" value={newSection} onChange={(e) => setNewSection(e.target.value)} style={{ width: 150 }} />
        </form>
      </div>
      {section && <p className="muted" style={{ marginTop: 0 }}>{sections.find((s) => s.key === section)?.description} Lo que subas aquí se guarda en esta sección.</p>}

      <details className="add-box" open={addOpen} onToggle={(e) => setAddOpen((e.target as HTMLDetailsElement).open)}>
        <summary><strong>+ Añadir contenido</strong> <span className="muted" style={{ fontSize: "0.85rem" }}>(archivos o vídeo de YouTube{section ? `, a ${secName(section)}` : ""})</span></summary>
      <div className="card" style={{ marginBottom: 10 }}>
        <p style={{ margin: "0 0 6px" }}><strong>Rama de lo que subas</strong> <span className="muted" style={{ fontSize: "0.85rem" }}>(opcional; puedes elegir varias y cambiarlas después)</span></p>
        <BranchPicker all={branches} value={uploadBranches} onChange={setUploadBranches} onCreated={loadBranches} />
        <p style={{ margin: "12px 0 6px" }}><strong>Autor o autores</strong> <span className="muted" style={{ fontSize: "0.85rem" }}>(opcional; escribe y elige de <Link href="/people">Autores</Link> o añade uno nuevo; en un estudio, en el orden del artículo)</span></p>
        <AuthorPicker value={uploadAuthors} onChange={setUploadAuthors} placeholder="Ej.: Schoenfeld…" />
      </div>
      <div
        className={`card drop ${over ? "over" : ""}`}
        onDragOver={(e) => { e.preventDefault(); setOver(true); }}
        onDragLeave={() => setOver(false)}
        onDrop={(e) => { e.preventDefault(); setOver(false); if (!busy) uploadFiles(e.dataTransfer.files); }}
      >
        <p>Arrastra aquí tus documentos o</p>
        <input ref={input} type="file" multiple accept=".pdf,.docx,.pptx,.epub,.md,.markdown,.txt,.srt,.vtt,audio/*,video/*" disabled={busy}
          onChange={(e) => e.target.files && uploadFiles(e.target.files)} />
        <p className="muted">
          Formatos admitidos: PDF, Word (DOCX), PowerPoint (PPTX), EPUB, Markdown, TXT, subtítulos (SRT/VTT), audio y vídeo (se transcriben){maxMb ? ` (máx. ${maxMb} MB por archivo)` : ""}. El original se guarda sin modificar.
        </p>
        {busy && <p>Subiendo…</p>}
      </div>
      <form className="row" style={{ gap: 6, marginTop: 10 }} onSubmit={addYoutube}>
        <input placeholder="Enlace de un vídeo de YouTube" value={yt} onChange={(e) => setYt(e.target.value)} style={{ maxWidth: 480 }} />
        <button disabled={busy || !yt.trim()}>Añadir vídeo de YouTube</button>
        <span className="muted" style={{ fontSize: "0.85rem" }}>Se guardan sus subtítulos (o se transcribe el audio si no tiene).</span>
      </form>
      </details>
      {results.length > 0 && (
          <ul className="results" style={{ textAlign: "left" }}>
            {results.map((r, i) => (
              <li key={i} className={r.ok ? "ok" : "error"}>{r.name}: {r.message}</li>
            ))}
          </ul>
        )}

      <div className="row" style={{ marginTop: 20 }}>
        <input placeholder="Buscar por título…" value={q} onChange={(e) => setQ(e.target.value)} style={{ maxWidth: 320 }} />
        <select value={branch} onChange={(e) => setBranch(e.target.value)} style={{ maxWidth: 220 }} aria-label="Rama">
          <option value="">Todas las ramas</option>
          {ordered(branches).map(({ d, depth }) => <option key={d.id} value={d.id}>{"\u00a0\u00a0".repeat(depth)}{d.name}</option>)}
        </select>
        <div style={{ minWidth: 220, maxWidth: 280 }}>
          <AuthorPicker single value={author ? [author] : []} onChange={(v) => setAuthor(v.find((a) => a.id) ?? null)} placeholder="Filtrar por autor…" />
        </div>
        <select value={sort} onChange={(e) => setSort(e.target.value)} style={{ maxWidth: 200 }} aria-label="Orden">
          <option value="recent">Más recientes</option>
          <option value="old">Más antiguas</option>
          <option value="title">Título (A-Z)</option>
          <option value="author">Autor (A-Z)</option>
        </select>
        <label className="muted" style={{ margin: 0 }}>
          <input type="checkbox" checked={archived} onChange={(e) => setArchived(e.target.checked)} style={{ width: "auto" }} />{" "}
          Ver archivados (papelera)
        </label>
      </div>
      {error && <p className="error">{error}</p>}
      {sel.size > 0 && (
        <div className="card row bulk" style={{ justifyContent: "flex-start", gap: 8, marginTop: 10 }}>
          <strong>{sel.size} seleccionada(s):</strong>
          {!archived && <button onClick={() => { if (confirm(`¿Archivar ${sel.size} fuente(s)? Se pueden restaurar desde la papelera.`)) bulk("archive"); }}>Archivar</button>}
          <select value="" onChange={(e) => e.target.value && bulk("section", e.target.value)} style={{ maxWidth: 200 }} aria-label="Añadir a sección">
            <option value="">Añadir a sección…</option>
            {sections.map((x) => <option key={x.key} value={x.key}>{x.name}</option>)}
          </select>
          <select value="" onChange={(e) => e.target.value && bulk("branch", e.target.value)} style={{ maxWidth: 220 }} aria-label="Añadir rama">
            <option value="">Añadir rama…</option>
            {ordered(branches).map(({ d, depth }) => <option key={d.id} value={d.id}>{"\u00a0\u00a0".repeat(depth)}{d.name}</option>)}
          </select>
          <div style={{ minWidth: 220 }}>
            <AuthorPicker single value={[]} onChange={(v) => v[0] && bulk("author", undefined, v[0])} placeholder="Añadir autor…" />
          </div>
          <button className="link" onClick={() => setSel(new Set())}>Quitar selección</button>
        </div>
      )}

      <div className="card table-wrap" style={{ marginTop: 12 }}>
        {items.length === 0 ? (
          <p className="muted">{q || archived ? "No hay resultados." : "La biblioteca está vacía."}</p>
        ) : (
          <table>
            <thead><tr>
              <th><input type="checkbox" aria-label="Seleccionar todas" checked={sel.size > 0 && sel.size === items.length}
                onChange={(e) => setSel(e.target.checked ? new Set(items.map((x) => x.id)) : new Set())} /></th>
              <th>Título</th><th>Tipo</th><th>Estado</th><th>Conocimiento</th><th>Añadido</th><th></th>
            </tr></thead>
            <tbody>
              {items.map((s) => {
                const v = s.versions[0];
                return (
                  <Fragment key={s.id}>
                  <tr>
                    <td><input type="checkbox" aria-label={`Seleccionar ${s.title}`} checked={sel.has(s.id)}
                      onChange={(e) => setSel((cur) => { const n = new Set(cur); if (e.target.checked) n.add(s.id); else n.delete(s.id); return n; })} /></td>
                    <td>
                      <Link href={`/sources/${s.id}`}><strong>{s.title}</strong></Link>
                      {s.authors?.length ? (
                        <div className="muted">{s.authors.map((a, i) => <Fragment key={a.id}>{i > 0 && "; "}<Link href={`/people/${a.id}`} className="muted">{a.name}</Link></Fragment>)}</div>
                      ) : s.authors_text && <div className="muted">{s.authors_text}</div>}
                      <div>{s.sections.map((k) => <span key={k} className="badge" style={{ marginRight: 4, fontSize: "0.75rem" }}>{secName(k)}</span>)}{(s.disciplines ?? []).map((d) => <span key={d.id} className="badge" style={{ marginRight: 4, fontSize: "0.75rem", borderStyle: "dashed" }} title="Rama">{d.name}</span>)}</div>
                      {s.publication_id && <div><Link className="badge" href={`/studies/${s.publication_id}`}>estudio</Link></div>}
                    </td>
                    <td>{s.url?.startsWith("https://www.youtube.com/") ? "YouTube" : v ? TYPE[v.mime] ?? v.mime : "—"}</td>
                    <td>
                      <span className="badge">{STATUS[s.status] ?? s.status}</span>
                      {details(v) && <div className="muted">{details(v)}</div>}
                      {s.error && <div className="error" style={{ fontSize: "0.85rem", maxWidth: 320 }}>{s.error}</div>}
                      {v?.extraction_info?.fallback_from && (
                        <div className="error" title="Docling falló con este archivo; se usó la extracción básica">
                          extracción básica (sin tablas)
                        </div>
                      )}
                      {noText(v) > 0 && (
                        <div className="muted" title={`Páginas: ${v!.extraction_info!.pages_without_text!.join(", ")}`}>
                          {noText(v)} pág. sin texto (¿escaneadas?)
                        </div>
                      )}
                    </td>
                    <td>
                      {s.concepts ? <Link href={`/sources/${s.id}#trata`}>{s.concepts} concepto(s)</Link>
                        : s.status === "ready" ? <button className="link" onClick={() => toggle(s.id, "extract")} title="Proponer conceptos y afirmaciones con IA">sin extraer · extraer</button>
                        : <span className="muted">—</span>}
                    </td>
                    <td>{new Date(s.created_at).toLocaleDateString("es-ES")}</td>
                    <td><details className="row-menu"><summary aria-label={`Acciones de ${s.title}`}>⋯</summary><div className="row-menu-items" onClick={(e) => { const d = (e.currentTarget.parentElement as HTMLDetailsElement); d.open = false; }}>
                      <Link href={`/sources/${s.id}`}>Abrir ficha</Link>
                      {v && <a href={sourceHref({ source_id: s.id, version_id: v.id, mime: v.mime, page: null })} target="_blank" rel="noopener">Abrir original</a>}
                      {s.status !== "archived" && (
                        <button onClick={() => toggle(s.id, "edit")} title="Cambiar título, autores o sección (p. ej. pasarlo a Libros)">
                          Editar
                        </button>
                      )}
                      {(s.status === "failed" || s.status === "ready") && (
                        <button onClick={() => reprocess(s)} title="Volver a extraer el texto">Reprocesar</button>
                      )}
                      {s.status === "ready" && (
                        <button onClick={() => toggle(s.id, "extract")} title="Proponer conceptos y afirmaciones con IA">
                          Extraer conocimiento
                        </button>
                      )}
                      {s.status !== "archived" && (
                        <button onClick={() => toggle(s.id, "study")} title="Indicar que este documento es un estudio">
                          {s.publication_id ? "Estudio…" : "Vincular a estudio"}
                        </button>
                      )}
                      <button onClick={() => toggleArchive(s)}>{s.status === "archived" ? "Restaurar" : "Archivar"}</button>
                      {s.status === "archived" && <button className="danger" onClick={() => remove(s)} style={{ color: "var(--danger)" }}>Eliminar definitivamente</button>}
                    </div></details></td>
                  </tr>
                  {panel?.id === s.id && (
                    <tr><td colSpan={7}>
                      {panel.kind === "extract"
                        ? <ExtractKnowledge sourceId={s.id} onClose={() => setPanel(null)} />
                        : panel.kind === "edit"
                          ? <SourceEdit key={s.id} source={s} sections={sections} branches={branches} onBranchesChanged={loadBranches} onDone={() => { load(); loadSecs(); }} />
                          : <StudyLink sourceId={s.id} current={s.publication_id} onDone={load} />}
                    </td></tr>
                  )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        )}
        <p className="muted" style={{ marginBottom: 0 }}>{total} fuente(s)</p>
      </div>
    </main>
  );
}
