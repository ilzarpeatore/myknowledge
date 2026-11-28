"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";

type Item = {
  id: string; type: string; page: number; text: string | null; comment: string | null;
  claim_id: string | null; card_id: string | null; version_id: string;
  concept: { slug: string; name: string } | null;
};
const KIND: Record<string, string> = { highlight: "Resaltado", underline: "Subrayado", strikeout: "Tachado", squiggly: "Ondulado", note: "Nota", text: "Nota" };

/** «Subrayados de este documento»: what you marked in it, in page order. A click takes
 *  the reader on this page to it; each one can become a claim or a card. */
export function SourceHighlights({ sourceId, onGo }: { sourceId: string; onGo: (page: number, quote: string | null) => void }) {
  const [items, setItems] = useState<Item[] | null>(null);
  const load = useCallback(() => {
    api<{ items: Item[] }>(`/api/annotations?${new URLSearchParams({ source_id: sourceId, limit: "500" })}`)
      .then((r) => setItems([...r.items].sort((a, b) => a.page - b.page))).catch(() => setItems([]));
  }, [sourceId]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {  // the reader saved a change
    const on = () => load();
    window.addEventListener("kos:annotations-saved", on);
    return () => window.removeEventListener("kos:annotations-saved", on);
  }, [load]);

  if (items === null) return <p className="muted">Cargando…</p>;
  if (!items.length) return <p className="muted" style={{ margin: 0 }}>Aún no has subrayado nada en este documento. En el visor, activa «Subrayar» y selecciona el texto; aparecerá aquí.</p>;
  const to = (it: Item, mode: string) => `/highlights?${new URLSearchParams({ source: sourceId, focus: it.id, mode })}`;
  return (
    <ul className="plain-list">
      {items.map((it) => (
        <li key={`${it.version_id}:${it.id}`}>
          <button type="button" className="link" onClick={() => onGo(it.page, it.text)}>p. {it.page} · {KIND[it.type] ?? it.type}</button>
          {it.text && <span> «{it.text}»</span>}
          {it.comment && <div className="muted">Nota: {it.comment}</div>}
          <div className="muted" style={{ fontSize: "0.85rem" }}>
            {it.claim_id ? <>afirmación{it.concept && <> en <Link href={`/concepts/${it.concept.slug}`}>{it.concept.name}</Link></>}</> : it.text && <Link href={to(it, "claim")}>→ afirmación</Link>}
            {" · "}
            {it.card_id ? "tarjeta" : it.text && <Link href={to(it, "card")}>→ tarjeta</Link>}
          </div>
        </li>
      ))}
    </ul>
  );
}
