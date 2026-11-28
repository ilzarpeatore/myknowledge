"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";

export type Highlight = {
  id: string;
  annotation_id: string;
  type: string;
  origin: string;
  page: number;
  location: string | null;
  highlighted_at: string | null;
  text: string | null;
  comment: string | null;
  claim_id: string | null;
  card_id: string | null;
  updated_at: string;
  source_id: string;
  version_id: string | null;
  source_title: string;
  concept: { id: string; slug: string; name: string } | null;
};

const KIND: Record<string, string> = {
  highlight: "Resaltado", underline: "Subrayado", strikeout: "Tachado",
  squiggly: "Ondulado", note: "Nota", text: "Nota",
};
export const ORIGIN: Record<string, string> = {
  reader: "en la app", kindle: "Kindle", readwise: "Readwise",
};

/** Where a highlight is inside its document: the reader's ones by page, the imported
 *  ones by the location the device gave («posición 2985-2986»). */
export function highlightWhere(h: Highlight): string {
  if (h.origin !== "reader") return h.location ?? "sin posición";
  return `p. ${h.page}`;
}

/** What you have highlighted inside this document: the ones you made in the app's
 *  reader and the ones imported from your e-reader, in reading order. */
export function SourceHighlights({ sourceId, versionId }: { sourceId: string; versionId?: string | null }) {
  const [items, setItems] = useState<Highlight[] | null>(null);
  const [total, setTotal] = useState(0);
  const [q, setQ] = useState("");

  const load = useCallback(async () => {
    const p = new URLSearchParams({ limit: "200" });
    if (q.trim()) p.set("q", q.trim());
    const r = await api<{ items: Highlight[]; total: number }>(
      `/api/sources/${sourceId}/highlights?${p}`,
    ).catch(() => ({ items: [] as Highlight[], total: 0 }));
    setItems(r.items);
    setTotal(r.total);
  }, [sourceId, q]);
  useEffect(() => {
    const t = setTimeout(load, 200);
    return () => clearTimeout(t);
  }, [load]);

  if (!items) return <div className="card"><p className="muted" style={{ margin: 0 }}>Cargando…</p></div>;
  if (!items.length && !q) {
    return (
      <div className="card">
        <p className="muted" style={{ margin: 0 }}>
          Nada subrayado todavía. En un PDF, abre el documento, activa «Subrayar» y selecciona el
          texto; si lo leíste en un Kindle o en Readwise, <Link href="/imports">importa tus subrayados</Link>.
        </p>
      </div>
    );
  }
  return (
    <>
      <div className="row" style={{ justifyContent: "flex-start", gap: 8, marginBottom: 8 }}>
        <input
          placeholder="Buscar en lo subrayado y en tus notas…"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          style={{ maxWidth: 360 }}
        />
        <span className="muted">{total} en este documento</span>
        <Link href={`/highlights?source=${sourceId}`} style={{ fontSize: "0.9rem" }}>
          verlos con todo lo demás
        </Link>
      </div>
      {items.length === 0 ? (
        <div className="card"><p className="muted" style={{ margin: 0 }}>Nada coincide.</p></div>
      ) : (
        <div className="card">
          {items.map((h) => (
            <div key={h.annotation_id} style={{ padding: "8px 0", borderBottom: "1px solid var(--border)" }}>
              <div className="muted" style={{ fontSize: "0.82rem" }}>
                {highlightWhere(h)} · {KIND[h.type] ?? h.type} · {ORIGIN[h.origin] ?? h.origin}
                {h.highlighted_at && ` · ${new Date(h.highlighted_at).toLocaleDateString("es-ES")}`}
              </div>
              {h.text && <div style={{ margin: "4px 0" }}>«{h.text}»</div>}
              {h.comment && <div className="muted" style={{ margin: "4px 0" }}>Nota: {h.comment}</div>}
              <div className="row" style={{ justifyContent: "flex-start", gap: 8, fontSize: "0.85rem" }}>
                {h.version_id ? (
                  <Link
                    href={`/read/${h.source_id}?${new URLSearchParams({
                      v: h.version_id,
                      page: String(h.page),
                      ...(h.text ? { q: h.text.slice(0, 400) } : {}),
                    })}`}
                  >
                    abrir donde está
                  </Link>
                ) : (
                  // imported: no position inside the file, but the text can be found
                  versionId &&
                  h.text && (
                    <Link
                      href={`/read/${h.source_id}?${new URLSearchParams({
                        v: versionId,
                        q: h.text.slice(0, 400),
                      })}`}
                    >
                      buscarlo en el documento
                    </Link>
                  )
                )}
                {h.claim_id ? (
                  <span className="badge">
                    afirmación
                    {h.concept && <> en <Link href={`/concepts/${h.concept.slug}`}>{h.concept.name}</Link></>}
                  </span>
                ) : (
                  h.text && (
                    <Link href={`/highlights?${new URLSearchParams({ source: sourceId, focus: h.id, mode: "claim" })}`}>
                      → afirmación
                    </Link>
                  )
                )}
                {h.card_id ? (
                  <span className="badge">tarjeta · <Link href="/study">Estudiar</Link></span>
                ) : (
                  h.text && (
                    <Link href={`/highlights?${new URLSearchParams({ source: sourceId, focus: h.id, mode: "card" })}`}>
                      → tarjeta
                    </Link>
                  )
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </>
  );
}
