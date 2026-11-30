"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { DocReader, FORMAT_NAMES, readableInApp } from "@/components/DocReader";
import { ExtractKnowledge } from "@/components/ExtractKnowledge";
import { Header } from "@/components/Header";
import { PdfViewer } from "@/components/PdfViewer";
import { SourceHighlights } from "@/components/SourceHighlights";
import { Speakers } from "@/components/Speakers";
import { SourceContribution } from "@/components/SourceContribution";
import { StudyLink } from "@/components/StudyLink";
import { api, ApiError } from "@/lib/api";
import { LINK_KIND } from "@/lib/analysis";
import { loadSections, type Section } from "@/lib/sections";
import { loadDisciplines, type Discipline } from "@/lib/disciplines";
import { SourceEdit } from "@/components/SourceEdit";
import { Chapters } from "@/components/Chapters";
import { useMe } from "@/lib/useMe";

type Version = {
  id: string; mime: string; original_filename: string | null; origin: string; stored: boolean; page_count: number | null;
  extraction_info?: { reprocess?: { reanchored: number; kept_old: number; citations_not_found: number } } | null;
};
type Source = {
  id: string; title: string; kind: string; status: string; authors_text: string | null; url: string | null;
  publication_id: string | null; sections: string[]; versions: Version[]; disciplines: { id: string; name: string }[];
  authors?: { id: string; name: string; role: string | null }[]; created_at: string;
};
const STATUS: Record<string, string> = { uploaded: "en cola", processing: "procesándose", ready: "lista", failed: "con error", archived: "archivada" };
const TYPE: Record<string, string> = {
  "application/pdf": "PDF", "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "Word",
  "application/vnd.openxmlformats-officedocument.presentationml.presentation": "PowerPoint", "application/epub+zip": "EPUB",
  "text/markdown": "Markdown", "text/plain": "Texto", "text/vtt": "Subtítulos", "application/x-subrip": "Subtítulos",
};
type Related = {
  concepts: { id: string; slug: string; name: string; claims: number }[];
  related: { id: string; title: string; kind: string; sections: string[]; shared_concepts: string[]; shared_count: number; link: { id: string; note: string | null; kind: string; status: string; origin: string } | null }[];
  courses: { id: string; title: string; lesson: { id: string; title: string; module: string | null } | null }[];
};

type SameWork = { reasons: string[]; sources: { id: string; title: string; created_at: string }[] };

export default function SourcePage() {
  const user = useMe();
  const { id } = useParams<{ id: string }>();
  const [s, setS] = useState<Source | null>(null);
  const [rel, setRel] = useState<Related | null>(null);
  const [sections, setSections] = useState<Section[]>([]);
  const [branches, setBranches] = useState<Discipline[]>([]);
  const loadBranches = useCallback(() => loadDisciplines().then(setBranches).catch(() => {}), []);
  const [all, setAll] = useState<{ id: string; title: string }[]>([]);
  const [linkTo, setLinkTo] = useState({ other: "", note: "" });
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [editing, setEditing] = useState(false);
  const [jump, setJump] = useState<{ page: number; quote: string | null; n: number } | null>(null);
  const [same, setSame] = useState<SameWork[]>([]);

  const load = useCallback(async () => {
    setS(await api<Source>(`/api/sources/${id}`));
    setRel(await api<Related>(`/api/sources/${id}/related`));
    setSame(await api<SameWork[]>(`/api/sources/${id}/same-work`).catch(() => []));
  }, [id]);
  useEffect(() => {
    if (!user) return;
    load().catch(() => setMsg({ ok: false, text: "Fuente no encontrada." }));
    loadSections().then(setSections).catch(() => {});
    loadBranches();
    api<{ items: { id: string; title: string }[] }>("/api/sources?limit=200").then((r) => setAll(r.items)).catch(() => {});
  }, [user, load]);

  async function act(fn: () => Promise<unknown>, ok: string) {
    try { await fn(); setMsg({ ok: true, text: ok }); await load(); }
    catch (e) { setMsg({ ok: false, text: e instanceof ApiError ? e.message : "Error." }); }
  }
  const name = (k: string) => sections.find((x) => x.key === k)?.name ?? k;

  if (!s) return <main><Header user={user} /><p className={msg ? "error" : "muted"}>{msg?.text ?? "Cargando…"}</p></main>;
  const v = s.versions.at(-1);
  const reprocessed = v?.extraction_info?.reprocess ?? null;
  const bySection = new Map<string, Related["related"]>();
  rel?.related.forEach((r) => (r.sections.length ? r.sections : ["recursos"]).forEach((k) => bySection.set(k, [...(bySection.get(k) ?? []), r])));

  return (
    <main>
      <Header user={user} />
      <p className="muted"><Link href="/library">← Biblioteca</Link></p>
      <h1 style={{ marginBottom: 4 }}>{s.title}</h1>
      <div className="facts">
        {s.authors?.length ? <span>{s.authors.map((a, i) => <span key={a.id}>{i > 0 && "; "}<Link href={`/people/${a.id}`}>{a.name}</Link></span>)}</span>
          : s.authors_text ? <span>{s.authors_text}</span> : null}
        <span>{s.url?.startsWith("https://www.youtube.com/") ? "YouTube" : v ? TYPE[v.mime] ?? v.mime : s.kind}{v?.page_count ? ` · ${v.page_count} págs.` : ""}</span>
        <span>{STATUS[s.status] ?? s.status}</span>
        {rel && <span>{rel.concepts.length} concepto(s) · {rel.concepts.reduce((n, c) => n + c.claims, 0)} afirmación(es)</span>}
        <span>añadida el {new Date(s.created_at).toLocaleDateString("es-ES")}</span>
        {s.sections.map((k) => <span key={k} className="badge">{name(k)}</span>)}
        {s.disciplines.map((d) => <span key={d.id} className="badge" style={{ borderStyle: "dashed" }}>{d.name}</span>)}
      </div>
      <p className="row" style={{ justifyContent: "flex-start", gap: 10, marginTop: 0 }}>
        <button onClick={() => setEditing(!editing)}>{editing ? "Cerrar edición" : "Editar"}</button>
        {v && <a href={`/api/sources/${s.id}/versions/${v.id}/file`} target="_blank" rel="noopener">Abrir original</a>}
        {s.url && <a href={s.url} target="_blank" rel="noopener noreferrer">Enlace</a>}
        {s.publication_id && <Link href={`/studies/${s.publication_id}`}>Ficha del estudio</Link>}
      </p>
      {same.map((g, i) => (
        <div key={i} className="card" style={{ marginBottom: 12, borderColor: "var(--warn, #c90)" }}>
          <strong>Parece el mismo artículo</strong> ({g.reasons.join("; ")}):
          <ul style={{ margin: "6px 0" }}>
            {g.sources.filter((o) => o.id !== s.id).map((o) => (
              <li key={o.id}>
                <Link href={`/sources/${o.id}`}>{o.title}</Link>{" "}
                <span className="muted">(añadida el {new Date(o.created_at).toLocaleDateString("es-ES")})</span>{" "}
                <button onClick={() => {
                  if (confirm(`¿Conservar esta fuente y archivar «${o.title}»? Sus subrayados, su lugar en cursos, secciones, ramas y enlaces pasan a esta. Lo que la cita la sigue citando (su texto se conserva archivado) y puedes restaurarla desde el archivo.`))
                    act(() => api(`/api/sources/${s.id}/join`, { method: "POST", body: JSON.stringify({ other_id: o.id }) }), "Unidas: la otra copia está en el archivo.");
                }}>Unir (conservar esta)</button>
              </li>
            ))}
          </ul>
        </div>
      ))}
      {editing && (
        <div className="card" style={{ marginBottom: 12 }}>
          <SourceEdit source={s} sections={sections} branches={branches} onBranchesChanged={loadBranches}
            onDone={() => { setEditing(false); load(); }} />
        </div>
      )}
      <nav className="toc" aria-label="En esta página">
        {v && (v.mime === "application/pdf" || readableInApp(v.mime)) && <a href="#leer">Leer</a>}
        <a href="#subrayados">Subrayados</a>
        {s.status === "ready" && <a href="#capitulos">{["video", "audio"].includes(s.kind) ? "Partes" : "Capítulos"}</a>}
        <a href="#trata">De qué trata</a><a href="#aporta">Qué aporta</a><a href="#relacionado">Relacionado</a><a href="#gestion">Gestión</a>
      </nav>
      {v && !v.stored && (
        <p className="error" style={{ marginTop: 0 }}>
          El original no está en el servidor (las copias de seguridad no incluyen tus archivos).
          Vuelve a subir {v.original_filename ? <>«{v.original_filename}»</> : "el mismo archivo"} desde la <Link href="/library">Biblioteca</Link>:
          volverá a su sitio con todo lo que ya tenía, sin procesarlo de nuevo.
        </p>
      )}
      {msg && <p className={msg.ok ? "ok" : "error"}>{msg.text}</p>}

      {v && (v.mime === "application/pdf" || readableInApp(v.mime)) && (
        <details open style={{ marginBottom: 12 }} id="leer">
          <summary>
            <strong>Leer el documento</strong>{" "}
            <span className="muted" style={{ fontSize: "0.85rem" }}>
              {v.mime !== "application/pdf" && FORMAT_NAMES[v.mime] ? `· ${FORMAT_NAMES[v.mime]} ` : ""}
              · <Link href={`/read/${s.id}?v=${v.id}`}>pantalla completa</Link>
            </span>
          </summary>
          {v.mime === "application/pdf"
            ? <PdfViewer url={`/api/sources/${s.id}/versions/${v.id}/file`} docKey={v.id} height="75vh" annotationsUrl={`/api/sources/${s.id}/versions/${v.id}/annotations`}
                page={jump?.page} quote={jump?.quote} jumpKey={jump?.n} />
            : <DocReader sourceId={s.id} versionId={v.id} mime={v.mime} height="70vh" />}
        </details>
      )}
      <h2 id="subrayados">Subrayados de este documento</h2>
      <div className="card">
        <SourceHighlights
          sourceId={s.id}
          versionId={v?.id ?? null}
          onGo={v?.mime === "application/pdf" ? (page, quote) => {
            setJump((j) => ({ page, quote, n: (j?.n ?? 0) + 1 }));
            document.getElementById("leer")?.scrollIntoView({ behavior: "smooth" });
          } : undefined}
        />
      </div>

      {v && ["video", "audio"].includes(s.kind) && s.status === "ready" && (
        <>
          <h2>Quién habla</h2>
          <p className="muted" style={{ marginTop: 0 }}>
            En una clase, una entrevista o una mesa redonda hay varias voces. Al distinguirlas, cada
            línea de la transcripción y cada cita dicen quién lo dijo.
          </p>
          <Speakers sourceId={s.id} versionId={v.id} />
        </>
      )}

      {s.status === "ready" && (
        <>
          <h2 id="capitulos">{["video", "audio"].includes(s.kind) ? "Partes de la clase" : "Capítulos"}</h2>
          {["video", "audio"].includes(s.kind) && (
            <p className="muted" style={{ marginTop: 0 }}>
              Una clase grabada no tiene páginas, así que sus partes salen de su
              transcripción: cada una con su minuto, y cada una con su resumen.
            </p>
          )}
          <Chapters sourceId={s.id} />
        </>
      )}

      <h2 id="trata">De qué trata ({rel?.concepts.length ?? 0} conceptos)</h2>
      <div className="card">
        {!rel || rel.concepts.length === 0 ? <p className="muted" style={{ margin: 0 }}>Aún no hay afirmaciones que citen esta fuente. Extrae conocimiento o crea afirmaciones desde la búsqueda.</p> :
          rel.concepts.map((c) => <Link key={c.id} href={`/concepts/${c.slug}`} className="badge" style={{ marginRight: 6, display: "inline-block", marginBottom: 4 }}>{c.name} ({c.claims})</Link>)}
      </div>

      <h2 id="aporta">Qué aporta a tu biblioteca</h2>
      <SourceContribution sourceId={s.id} />

      <h2 id="relacionado">Relacionado en otras secciones</h2>
      <p className="muted" style={{ marginTop: 0 }}>Fuentes que tratan los mismos conceptos, y las que tú has enlazado.</p>
      {bySection.size === 0 ? <div className="card"><p className="muted" style={{ margin: 0 }}>Nada todavía.</p></div> : (
        <div className="grid" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(280px, 1fr))" }}>
          {[...bySection.entries()].sort((a, b) => sections.findIndex((x) => x.key === a[0]) - sections.findIndex((x) => x.key === b[0])).map(([k, items]) => (
            <div className="card" key={k}>
              <strong>{name(k)}</strong>
              {items.map((r) => (
                <div key={r.id} style={{ marginTop: 6 }}>
                  <Link href={`/sources/${r.id}`}>{r.title}</Link>
                  <div className="muted" style={{ fontSize: "0.85rem" }}>
                    {r.shared_count > 0 && <>{r.shared_count} concepto(s) en común: {r.shared_concepts.join(", ")}</>}
                    {r.link && <> {r.shared_count > 0 ? "· " : ""}{r.link.status === "proposed" ? "enlace propuesto" : "enlazado"} ({LINK_KIND[r.link.kind] ?? r.link.kind}){r.link.note ? `: ${r.link.note}` : ""} <button style={{ fontSize: "0.75rem", padding: "0 6px" }} onClick={() => act(() => api(`/api/source-links/${r.link!.id}`, { method: "DELETE" }), "Enlace quitado.")}>quitar</button></>}
                  </div>
                </div>
              ))}
            </div>
          ))}
        </div>
      )}
      <form className="row card" style={{ justifyContent: "flex-start", gap: 6, marginTop: 10 }}
        onSubmit={(e) => { e.preventDefault(); if (linkTo.other) act(() => api(`/api/sources/${id}/links`, { method: "POST", body: JSON.stringify({ other_id: linkTo.other, note: linkTo.note || null }) }), "Enlazado.").then(() => setLinkTo({ other: "", note: "" })); }}>
        <span>Enlazar con</span>
        <select value={linkTo.other} onChange={(e) => setLinkTo({ ...linkTo, other: e.target.value })} style={{ maxWidth: 320 }}>
          <option value="">— elige una fuente —</option>
          {all.filter((x) => x.id !== id).map((x) => <option key={x.id} value={x.id}>{x.title}</option>)}
        </select>
        <input placeholder="nota (opcional): p. ej. «libro que recomienda el curso»" value={linkTo.note} onChange={(e) => setLinkTo({ ...linkTo, note: e.target.value })} style={{ maxWidth: 360 }} />
        <button disabled={!linkTo.other}>Enlazar</button>
      </form>


      {rel && rel.courses.length > 0 && (
        <>
          <h2>Cursos que la usan</h2>
          <div className="card">
            {rel.courses.map((c) => (
              <div key={`${c.id}-${c.lesson?.id ?? ""}`}>
                <Link href={`/learning/courses/${c.id}`}>{c.title}</Link>
                {c.lesson && (
                  <span className="muted">
                    {c.lesson.module ? ` · ${c.lesson.module}` : ""} ·{" "}
                    <Link href={`/learning/lessons/${c.lesson.id}`}>{c.lesson.title}</Link>
                  </span>
                )}
              </div>
            ))}
          </div>
        </>
      )}

      <h2 id="gestion">Gestión</h2>
      {s.url?.startsWith("https://www.youtube.com/") && (
        <p className="card">
          <button onClick={() => { if (confirm("¿Volver a descargar los subtítulos (o el audio) de YouTube? La transcripción actual se sustituye; el archivo anterior se conserva.")) act(() => api(`/api/sources/${id}/refetch`, { method: "POST" }), "Descargando de nuevo; tardará unos minutos."); }}>
            Volver a descargar de YouTube
          </button>{" "}
          <span className="muted" style={{ fontSize: "0.85rem" }}>Útil si la transcripción salió en otro idioma o incompleta.</span>
        </p>
      )}
      {v && v.stored && ["ready", "failed"].includes(s.status) && !s.url?.startsWith("https://www.youtube.com/") && (
        <p className="card">
          <button onClick={() => {
            if (confirm("¿Volver a extraer el texto de este archivo? Las citas que ya tienes se recolocan en el texto nuevo; si alguna frase ya no aparece, su cita se conserva sobre el texto anterior, marcado como tal. No se borra nada."))
              act(() => api(`/api/sources/${id}/reprocess`, { method: "POST" }), "Extrayendo de nuevo; tardará unos minutos.");
          }}>
            Volver a extraer el texto
          </button>{" "}
          <span className="muted" style={{ fontSize: "0.85rem" }}>
            Útil tras una mejora del extractor o del OCR. Tus afirmaciones, tarjetas y definiciones siguen citando su frase.
          </span>
          {reprocessed && (reprocessed.reanchored > 0 || reprocessed.kept_old > 0) && (
            <span className="muted" style={{ display: "block", fontSize: "0.85rem", marginTop: 6 }}>
              Última vez: {reprocessed.reanchored} cita(s) recolocada(s) en el texto nuevo
              {reprocessed.kept_old > 0 && <>; {reprocessed.citations_not_found} ya no aparecen tal cual y siguen
                citando el texto anterior ({reprocessed.kept_old} fragmento(s), marcados «texto anterior» al leer)</>}.
            </span>
          )}
        </p>
      )}
      {s.status === "ready" && (
        <>
          <h3>Conocimiento</h3>
          <div className="card"><ExtractKnowledge sourceId={s.id} onClose={() => {}} /></div>
          <h3>¿Es un estudio científico?</h3>
          <div className="card"><StudyLink sourceId={s.id} current={s.publication_id} onDone={load} /></div>
        </>
      )}
    </main>
  );
}
