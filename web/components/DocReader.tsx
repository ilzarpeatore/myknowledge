"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/lib/api";

/** One citable fragment of a document, as the API gives it. */
export type ReadItem = {
  segment_id: string;
  ordinal: number;
  page: number | null;
  slide: number | null;
  section: string | null;
  t_start_ms: number | null;
  speaker: string | null;
  /** kept after a reprocess because something still cites it */
  superseded?: boolean;
  text: string;
};
type ReadPage = {
  mime: string;
  extractor: string | null;
  markdown: boolean;
  total: number;
  offset: number;
  pages: number | null;
  slides: number | null;
  items: ReadItem[];
};

const PAGE = 150;

export const FORMAT_NAMES: Record<string, string> = {
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "Word",
  "application/vnd.openxmlformats-officedocument.presentationml.presentation": "PowerPoint",
  "application/epub+zip": "EPUB",
  "text/markdown": "Markdown",
  "text/plain": "Texto",
  "text/vtt": "Subtítulos",
  "application/x-subrip": "Subtítulos",
};

/** Formats this reader shows inside the app (the PDF has its own viewer). */
export function readableInApp(mime: string | undefined | null): boolean {
  return !!mime && mime !== "application/pdf" && !mime.startsWith("audio/") && !mime.startsWith("video/");
}

function norm(s: string) {
  return s.replace(/\s+/g, " ").trim().toLowerCase();
}

/** The quote marked inside a fragment's text, when it is there. */
function Marked({ text, quote }: { text: string; quote: string | null }) {
  if (!quote || quote.length < 4) return <>{text}</>;
  const hay = norm(text);
  const needle = norm(quote).slice(0, 300);
  let at = hay.indexOf(needle);
  let len = needle.length;
  if (at < 0) {
    // the first words are enough: extracted text can differ in spacing
    const words = needle.split(" ").slice(0, 8).join(" ");
    if (words.length < 10) return <>{text}</>;
    at = hay.indexOf(words);
    len = words.length;
    if (at < 0) return <>{text}</>;
  }
  // map the position in the normalised text back to the original one
  let seen = 0;
  let start = -1;
  let end = text.length;
  let prevSpace = false;
  for (let i = 0; i <= text.length; i++) {
    const ch = text[i] ?? " ";
    const space = /\s/.test(ch);
    if (space && prevSpace) continue;
    if (seen === at && start < 0) start = i;
    if (seen === at + len) { end = i; break; }
    seen++;
    prevSpace = space;
  }
  if (start < 0) return <>{text}</>;
  return (
    <>
      {text.slice(0, start)}
      <mark>{text.slice(start, end)}</mark>
      {text.slice(end)}
    </>
  );
}

/** Light Markdown: the headings Docling writes («## Volumen») as headings, and a
 *  table as a table. Nothing else is interpreted: the text is shown as it is stored,
 *  which is the text the citations point at. */
function Body({ text, quote, markdown }: { text: string; quote: string | null; markdown: boolean }) {
  if (!markdown) return <div className="doc-unit-text"><Marked text={text} quote={quote} /></div>;
  const blocks: { kind: "head" | "table" | "text"; level?: number; lines: string[] }[] = [];
  for (const line of text.split("\n")) {
    const head = /^(#{1,6})\s+(.*)$/.exec(line);
    const isTable = line.startsWith("|");
    const last = blocks[blocks.length - 1];
    if (head) blocks.push({ kind: "head", level: head[1].length, lines: [head[2]] });
    else if (isTable && last?.kind === "table") last.lines.push(line);
    else if (isTable) blocks.push({ kind: "table", lines: [line] });
    else if (last?.kind === "text") last.lines.push(line);
    else blocks.push({ kind: "text", lines: [line] });
  }
  return (
    <div className="doc-unit-text">
      {blocks.map((b, i) => {
        const body = b.lines.join("\n");
        if (b.kind === "head") {
          const size = Math.max(0.95, 1.25 - (b.level ?? 1) * 0.07);
          return (
            <div key={i} style={{ fontWeight: 600, fontSize: `${size}rem`, margin: "8px 0 2px" }}>
              <Marked text={body} quote={quote} />
            </div>
          );
        }
        if (b.kind === "table") {
          return <div key={i} className="doc-table"><Marked text={body} quote={quote} /></div>;
        }
        return <div key={i}><Marked text={body} quote={quote} /></div>;
      })}
    </div>
  );
}

function label(item: ReadItem): string {
  const bits: string[] = [];
  if (item.slide) bits.push(`Diapositiva ${item.slide}`);
  else if (item.page) bits.push(`p. ${item.page}`);
  if (item.t_start_ms != null) {
    const s = Math.round(item.t_start_ms / 1000);
    bits.push(`${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`);
  }
  if (item.speaker) bits.push(item.speaker);
  return bits.join(" · ");
}

/** Reads a document that is not a PDF inside the app: Word, PowerPoint, EPUB,
 *  Markdown, plain text and subtitles. It shows the text the library extracted, which
 *  is the very text the citations point at: each block is a citable fragment with its
 *  slide, page or section, and a citation (``segment``/``quote``) opens at it with the
 *  sentence highlighted. In a presentation each slide is shown with its own text. */
export function DocReader({
  sourceId,
  versionId,
  mime,
  segmentId,
  quote,
  height = "70vh",
}: {
  sourceId: string;
  versionId: string;
  mime: string;
  segmentId?: string | null;
  quote?: string | null;
  height?: string;
}) {
  const [doc, setDoc] = useState<ReadPage | null>(null);
  const [items, setItems] = useState<ReadItem[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [find, setFind] = useState("");
  const [outline, setOutline] = useState(false);
  const jumped = useRef(false);
  const body = useRef<HTMLDivElement>(null);

  const load = useCallback(
    async (offset: number) => {
      setLoading(true);
      try {
        const r = await api<ReadPage>(
          `/api/sources/${sourceId}/versions/${versionId}/read?offset=${offset}&limit=${PAGE}`,
        );
        setDoc(r);
        setItems((prev) => (offset ? [...prev, ...r.items] : r.items));
      } catch {
        setErr("No se pudo leer el documento.");
      } finally {
        setLoading(false);
      }
    },
    [sourceId, versionId],
  );
  useEffect(() => { jumped.current = false; setItems([]); load(0); }, [load]);

  // keep asking for more pages until the cited fragment is loaded
  useEffect(() => {
    if (!doc || !segmentId || jumped.current) return;
    if (items.some((i) => i.segment_id === segmentId)) return;
    if (items.length < doc.total && !loading) load(items.length);
  }, [doc, items, segmentId, loading, load]);

  useEffect(() => {
    if (!segmentId || jumped.current) return;
    const node = body.current?.querySelector(`[data-segment="${segmentId}"]`);
    if (node) {
      jumped.current = true;
      node.scrollIntoView({ block: "center" });
    }
  }, [items, segmentId]);

  const sections = useMemo(() => {
    const out: { key: string; label: string; segment: string }[] = [];
    for (const item of items) {
      const name = item.slide ? `Diapositiva ${item.slide}` : item.section;
      if (!name) continue;
      if (out.length && out[out.length - 1].label === name) continue;
      out.push({ key: `${item.ordinal}`, label: name, segment: item.segment_id });
    }
    return out;
  }, [items]);

  const shown = useMemo(() => {
    const needle = norm(find);
    if (needle.length < 2) return items;
    return items.filter((i) => norm(i.text).includes(needle));
  }, [items, find]);

  if (err) {
    return (
      <p className="card">
        {err}{" "}
        <a href={`/api/sources/${sourceId}/versions/${versionId}/file`} target="_blank" rel="noopener">
          Abrir el original
        </a>
        .
      </p>
    );
  }
  if (!doc) return <p className="muted">Cargando el documento…</p>;
  if (doc.total === 0) {
    return (
      <p className="card muted">
        Este archivo aún no tiene texto extraído (¿se está procesando?). Mientras tanto,{" "}
        <a href={`/api/sources/${sourceId}/versions/${versionId}/file`} target="_blank" rel="noopener">
          abre el original
        </a>
        .
      </p>
    );
  }
  const isSlides = !!doc.slides;
  return (
    <div className="doc-reader" style={{ height }}>
      <div className="doc-reader-bar">
        {sections.length > 1 && (
          <button type="button" onClick={() => setOutline(!outline)} aria-pressed={outline} title="Índice">
            ☰
          </button>
        )}
        <span className="muted" style={{ fontSize: "0.85rem" }}>
          {FORMAT_NAMES[doc.mime] ?? doc.mime}
          {isSlides ? ` · ${doc.slides} diapositivas` : doc.pages ? ` · ${doc.pages} páginas` : ""}
          {` · ${doc.total} fragmentos`}
        </span>
        <input
          placeholder="Buscar en el documento…"
          value={find}
          onChange={(e) => setFind(e.target.value)}
          style={{ maxWidth: 240 }}
        />
        <a
          href={`/api/sources/${sourceId}/versions/${versionId}/file`}
          target="_blank"
          rel="noopener"
          style={{ fontSize: "0.85rem" }}
        >
          descargar el original
        </a>
      </div>
      <div className="doc-reader-body">
        {sections.length > 1 && (
          <div className={`doc-reader-outline${outline ? " open" : ""}`}>
            {sections.map((s) => (
              <button
                key={s.key}
                type="button"
                onClick={() => {
                  body.current
                    ?.querySelector(`[data-segment="${s.segment}"]`)
                    ?.scrollIntoView({ block: "start" });
                  setOutline(false);
                }}
              >
                {s.label}
              </button>
            ))}
          </div>
        )}
        <div className="doc-reader-pages" ref={body}>
          {find && shown.length === 0 && <p className="muted">Nada coincide en lo cargado.</p>}
          {shown.map((item) => (
            <div
              key={item.segment_id}
              data-segment={item.segment_id}
              className={`doc-unit${item.segment_id === segmentId ? " target" : ""}${isSlides ? " doc-slide" : ""}`}
            >
              <div className="doc-unit-head">
                {item.superseded && (
                  <span className="badge" title="Este texto ya no está en la extracción actual; se conserva porque algo lo cita">
                    texto anterior
                  </span>
                )}
                {label(item) && <span>{label(item)}</span>}
                {item.section && !item.slide && <span>{item.section}</span>}
              </div>
              <Body
                text={item.text}
                markdown={doc.markdown}
                quote={item.segment_id === segmentId ? (quote ?? null) : find || null}
              />
            </div>
          ))}
          {items.length < doc.total && (
            <p style={{ marginTop: 12 }}>
              <button type="button" disabled={loading} onClick={() => load(items.length)}>
                {loading ? "Cargando…" : `Ver más (${items.length} de ${doc.total})`}
              </button>
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
