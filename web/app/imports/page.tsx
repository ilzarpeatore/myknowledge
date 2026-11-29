"use client";

import Link from "next/link";
import { useRef, useState } from "react";
import { Header } from "@/components/Header";
import { api, ApiError } from "@/lib/api";
import { useMe } from "@/lib/useMe";

type BibItem = {
  title: string; authors: string[]; year: number | null; doi: string | null; entry_type: string;
  study: string; publication_id: string | null; fields_filled: string[]; new_authors: string[];
  linked_authors: number; attachment: string; attachment_name: string | null;
  source_id: string | null; linked_references: number; note: string | null;
};
type BibOut = {
  format: string; file: string | null; has_files: boolean; dry_run: boolean; entries: number;
  new_studies: number; existing_studies: number; invalid: number; new_authors: string[];
  files_imported: number; files_duplicate: number; files_missing: number; files_pending: number;
  references_linked: number; items: BibItem[];
};
type BookItem = {
  title: string; author: string | null; highlights: number; matched_by: string;
  source_id: string | null; source_title: string | null; imported: number; already: number;
  created_source: boolean;
};
type HlOut = {
  format: string; dry_run: boolean; highlights: number; books: number; matched_books: number;
  unmatched_books: number; imported: number; already: number; items: BookItem[];
};

const ATTACHMENT: Record<string, string> = {
  none: "sin archivo", pending: "se subirá", imported: "subido", duplicate: "ya estaba",
  missing: "no está en el zip", too_large: "demasiado grande", unsupported: "formato no admitido",
};
const MATCHED: Record<string, string> = {
  title: "por el título", "title+author": "por título y autor", partial: "por parte del título",
  chosen: "la fuente que elegiste", created: "fuente creada", ambiguous: "varias fuentes posibles",
  none: "no está en la biblioteca",
};

function send(path: string, file: File, fields: Record<string, string>) {
  const body = new FormData();
  body.append("file", file);
  for (const [k, v] of Object.entries(fields)) body.append(k, v);
  return api(path, { method: "POST", body });
}

/** Bringing in what you already have in other tools: your bibliography from a
 *  reference manager, and the highlights of your e-reader. Both are checked first:
 *  nothing is written until you confirm. */
export default function ImportsPage() {
  const user = useMe();
  return (
    <main>
      <Header user={user} />
      <h1>Importar de otras herramientas</h1>
      <p className="muted" style={{ marginTop: 0 }}>
        Primero se mira el archivo y se dice qué haría; nada se guarda hasta que lo confirmas, e
        importar dos veces no duplica nada.
      </p>
      <p className="card" style={{ marginBottom: 0 }}>
        ¿Un curso entero (carpetas de módulos con sus clases)? Impórtalo desde{" "}
        <Link href="/learning#importar-curso">Aprendizaje → Importar un curso entero</Link>: crea los
        módulos y las lecciones con cada archivo en su sitio.
      </p>
      <Bibliography />
      <Highlights />
    </main>
  );
}

function Bibliography() {
  const [out, setOut] = useState<BibOut | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [withFiles, setWithFiles] = useState(true);
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);

  async function run(dry: boolean) {
    if (!file) return;
    setBusy(true); setErr(null);
    try {
      setOut(await send("/api/imports/bibliography", file, {
        dry_run: String(dry),
        import_files: String(withFiles),
      }) as BibOut);
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : "No se pudo leer el archivo.");
      setOut(null);
    } finally { setBusy(false); }
  }

  return (
    <section>
      <h2>Bibliografía (Zotero, Mendeley, EndNote)</h2>
      <div className="card">
        <p style={{ marginTop: 0 }}>
          Un archivo <code>.bib</code> o <code>.ris</code>, o el <code>.zip</code> que escribe
          Zotero al exportar una colección <strong>con los archivos</strong>. Cada registro pasa a{" "}
          <Link href="/studies">Estudios</Link>, sus autores a <Link href="/people">Autores</Link>, el
          PDF adjunto a la <Link href="/library">Biblioteca</Link> enlazado a su estudio, y las{" "}
          <Link href="/references">referencias</Link> de tus documentos que son esa obra quedan
          enlazadas.
        </p>
        <input
          ref={input}
          type="file"
          accept=".bib,.bibtex,.ris,.zip,application/zip,text/plain"
          onChange={(e) => { setFile(e.target.files?.[0] ?? null); setOut(null); setErr(null); }}
        />
        <label style={{ display: "flex", gap: 6, alignItems: "center", marginTop: 10 }}>
          <input
            type="checkbox"
            checked={withFiles}
            onChange={(e) => setWithFiles(e.target.checked)}
            style={{ width: "auto" }}
          />
          Subir también los PDF adjuntos del zip
        </label>
        <div className="row" style={{ justifyContent: "flex-start", gap: 8, marginTop: 10 }}>
          <button disabled={!file || busy} onClick={() => run(true)}>Ver qué haría</button>
          {out?.dry_run && (
            <button className="primary" disabled={busy} onClick={() => run(false)}>
              Importar {out.entries} registro(s)
            </button>
          )}
        </div>
        {err && <p className="error">{err}</p>}
        {out && (
          <>
            <p className={out.dry_run ? "muted" : "ok"} style={{ marginBottom: 4 }}>
              {out.dry_run ? "Vista previa" : "Importado"}: {out.entries} registro(s) de{" "}
              {out.format === "bibtex" ? "BibTeX" : "RIS"}
              {out.file ? ` (${out.file})` : ""} · {out.new_studies} estudio(s) nuevo(s),{" "}
              {out.existing_studies} ya estaban
              {out.invalid ? `, ${out.invalid} sin título ni autores` : ""} ·{" "}
              {out.new_authors.length} autor(es) nuevo(s) · {out.references_linked} referencia(s)
              enlazada(s)
              {out.has_files &&
                ` · PDF: ${out.dry_run ? `${out.files_pending} por subir` : `${out.files_imported} subidos`}${
                  out.files_duplicate ? `, ${out.files_duplicate} ya estaban` : ""
                }${out.files_missing ? `, ${out.files_missing} no están en el zip` : ""}`}
            </p>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr><th>Registro</th><th>Autores</th><th>Estudio</th><th>PDF</th><th>Refs.</th></tr>
                </thead>
                <tbody>
                  {out.items.slice(0, 200).map((it, i) => (
                    <tr key={`${it.doi ?? it.title}-${i}`}>
                      <td>
                        {it.publication_id && !out.dry_run ? (
                          <Link href={`/studies/${it.publication_id}`}>{it.title}</Link>
                        ) : (
                          it.title
                        )}
                        <div className="muted">
                          {[it.year, it.doi].filter(Boolean).join(" · ")}
                          {it.note ? ` · ${it.note}` : ""}
                        </div>
                      </td>
                      <td className="muted">{it.authors.slice(0, 3).join("; ")}{it.authors.length > 3 ? "…" : ""}</td>
                      <td>
                        {it.study === "new_study" ? "nuevo" : it.study === "invalid" ? "no se pudo" : "ya estaba"}
                        {it.fields_filled.length > 0 && (
                          <div className="muted">completa: {it.fields_filled.join(", ")}</div>
                        )}
                      </td>
                      <td>
                        {ATTACHMENT[it.attachment] ?? it.attachment}
                        {it.source_id && (
                          <div><Link href={`/sources/${it.source_id}`}>abrir</Link></div>
                        )}
                      </td>
                      <td>{it.linked_references || ""}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {out.items.length > 200 && (
              <p className="muted">Se muestran los 200 primeros de {out.items.length}.</p>
            )}
          </>
        )}
      </div>
    </section>
  );
}

function Highlights() {
  const [out, setOut] = useState<HlOut | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [create, setCreate] = useState(false);
  const [file, setFile] = useState<File | null>(null);

  async function run(dry: boolean) {
    if (!file) return;
    setBusy(true); setErr(null);
    try {
      setOut(await send("/api/imports/highlights", file, {
        dry_run: String(dry),
        create_missing: String(create),
      }) as HlOut);
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : "No se pudo leer el archivo.");
      setOut(null);
    } finally { setBusy(false); }
  }

  return (
    <section>
      <h2>Subrayados del lector (Kindle, Readwise)</h2>
      <div className="card">
        <p style={{ marginTop: 0 }}>
          El archivo <code>My Clippings.txt</code> del Kindle (está en el propio aparato, en la
          carpeta <code>documents</code>) o una exportación de Readwise (CSV o JSON). Cada libro se
          empareja con una fuente de tu biblioteca por título y autor, y sus subrayados aparecen en
          la página del documento y en <Link href="/highlights">Subrayados</Link>, con su posición y
          su nota.
        </p>
        <input
          type="file"
          accept=".txt,.csv,.json,text/plain,text/csv,application/json"
          onChange={(e) => { setFile(e.target.files?.[0] ?? null); setOut(null); setErr(null); }}
        />
        <label style={{ display: "flex", gap: 6, alignItems: "center", marginTop: 10 }}>
          <input
            type="checkbox"
            checked={create}
            onChange={(e) => setCreate(e.target.checked)}
            style={{ width: "auto" }}
          />
          Crear una fuente (libro sin archivo) para los libros que no estén en la biblioteca
        </label>
        <div className="row" style={{ justifyContent: "flex-start", gap: 8, marginTop: 10 }}>
          <button disabled={!file || busy} onClick={() => run(true)}>Ver qué haría</button>
          {out?.dry_run && (
            <button className="primary" disabled={busy} onClick={() => run(false)}>
              Importar
            </button>
          )}
        </div>
        {err && <p className="error">{err}</p>}
        {out && (
          <>
            <p className={out.dry_run ? "muted" : "ok"} style={{ marginBottom: 4 }}>
              {out.dry_run ? "Vista previa" : "Importado"}: {out.highlights} subrayado(s) de{" "}
              {out.books} libro(s) ({out.format === "kindle" ? "Kindle" : "Readwise"}) ·{" "}
              {out.matched_books} emparejado(s), {out.unmatched_books} sin fuente ·{" "}
              {out.imported} {out.dry_run ? "se importarían" : "importados"}
              {out.already ? `, ${out.already} ya estaban` : ""}
            </p>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr><th>Libro</th><th>Subrayados</th><th>Fuente</th></tr>
                </thead>
                <tbody>
                  {out.items.map((b, i) => (
                    <tr key={`${b.title}-${i}`}>
                      <td>
                        {b.title}
                        {b.author && <div className="muted">{b.author}</div>}
                      </td>
                      <td>
                        {b.highlights}
                        {b.already > 0 && <div className="muted">{b.already} ya estaban</div>}
                      </td>
                      <td>
                        {b.source_id ? (
                          <>
                            <Link href={`/sources/${b.source_id}`}>{b.source_title}</Link>
                            <div className="muted">{MATCHED[b.matched_by] ?? b.matched_by}</div>
                          </>
                        ) : (
                          <span className="muted">
                            {MATCHED[b.matched_by] ?? b.matched_by}
                            {out.dry_run &&
                              " · sube el libro a la biblioteca, o marca la casilla de arriba"}
                          </span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </div>
    </section>
  );
}
