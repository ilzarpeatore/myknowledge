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
  return h.origin === "reader" ? `p. ${h.page}` : (h.location ?? "sin posición");
}

/** «Subrayados de este documento»: what you marked in it (in the app's reader) and
 *  what you imported from your e-reader, in reading order. With ``onGo`` a click
 *  takes the reader on this page to it; each one can become a claim or a card. */
export function SourceHighlights({
  sourceId,
  versionId,
  onGo,
}: {
  sourceId: string;
  versionId?: string | null;
  onGo?: (page: number, quote: string | null) => void;
}) {
  const [items, setItems] = useState<Highlight[] | null>(null);
  const [total, setTotal] = useState(0);
  const [q, setQ] = useState("");

  const load = useCallback(async () => {
    const p = new URLSearchParams({ limit: "500" });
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
  useEffect(() => {  // the reader saved a change
    const on = () => load();
    window.addEventListener("kos:annotations-saved", on);
    return () => window.removeEventListener("kos:annotations-saved", on);
  }, [load]);

  if (items === null) return <p className="muted">Cargando…</p>;
  if (!items.length && !q) {
    return (
      <p className="muted" style={{ margin: 0 }}>
        Aún no has subrayado nada en este documento. En el visor, activa «Subrayar» y selecciona
        el texto; aparecerá aquí. Si lo leíste en un Kindle o en Readwise,{" "}
        <Link href="/imports">importa tus subrayados</Link>.
      </p>
    );
  }
  const to = (it: Highlight, mode: string) =>
    `/highlights?${new URLSearchParams({ source: sourceId, focus: it.id, mode })}`;
  const readHref = (it: Highlight) =>
    `/read/${it.source_id}?${new URLSearchParams({
      v: it.version_id ?? versionId ?? "",
      ...(it.version_id ? { page: String(it.page) } : {}),
      ...(it.text ? { q: it.text.slice(0, 400) } : {}),
    })}`;
  return (
    <>
      {total > 4 && (
        <div className="row" style={{ justifyContent: "flex-start", gap: 8, marginBottom: 8 }}>
          <input
            placeholder="Buscar en lo subrayado y en tus notas…"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            style={{ maxWidth: 320 }}
          />
          <span className="muted">{total} en este documento</span>
        </div>
      )}
      {items.length === 0 ? (
        <p className="muted" style={{ margin: 0 }}>Nada coincide.</p>
      ) : (
        <ul className="plain-list">
          {items.map((it) => (
            <li key={it.annotation_id}>
              {onGo && (it.version_id || versionId) ? (
                <button
                  type="button"
                  className="link"
                  onClick={() => onGo(it.version_id ? it.page : 1, it.text)}
                >
                  {highlightWhere(it)} · {KIND[it.type] ?? it.type}
                </button>
              ) : versionId || it.version_id ? (
                <Link href={readHref(it)}>{highlightWhere(it)} · {KIND[it.type] ?? it.type}</Link>
              ) : (
                <span className="muted">{highlightWhere(it)} · {KIND[it.type] ?? it.type}</span>
              )}
              {it.origin !== "reader" && <span className="badge" style={{ marginLeft: 6 }}>{ORIGIN[it.origin] ?? it.origin}</span>}
              {it.text && <span> «{it.text}»</span>}
              {it.comment && <div className="muted">Nota: {it.comment}</div>}
              <div className="muted" style={{ fontSize: "0.85rem" }}>
                {it.claim_id ? (
                  <>afirmación{it.concept && <> en <Link href={`/concepts/${it.concept.slug}`}>{it.concept.name}</Link></>}</>
                ) : (
                  it.text && <Link href={to(it, "claim")}>→ afirmación</Link>
                )}
                {" · "}
                {it.card_id ? "tarjeta" : it.text && <Link href={to(it, "card")}>→ tarjeta</Link>}
              </div>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}
