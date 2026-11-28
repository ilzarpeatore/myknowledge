"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { where, type PickedEvidence } from "@/lib/knowledge";

type Hit = { segment_id: string; source_title: string; page: number | null; section: string | null; slide?: number | null; t_ms?: number | null; snippet: string };

/** Find the fragment a new claim rests on without leaving the page: search the
 *  library and pick one. */
export function FragmentSearch({ initial, onPick }: { initial: string; onPick: (p: PickedEvidence) => void }) {
  const [q, setQ] = useState(initial);
  const [hits, setHits] = useState<Hit[] | null>(null);
  useEffect(() => {
    const text = q.trim();
    if (text.length < 3) { setHits(null); return; }
    const t = setTimeout(() => api<Hit[]>(`/api/search?${new URLSearchParams({ q: text, limit: "8" })}`).then(setHits).catch(() => setHits([])), 300);
    return () => clearTimeout(t);
  }, [q]);
  return (
    <div>
      <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Busca el fragmento en tu biblioteca (palabras de la frase)" />
      {hits && hits.length === 0 && <p className="muted">Nada encontrado.</p>}
      {hits && hits.length > 0 && (
        <ul className="plain-list" style={{ maxHeight: 320, overflowY: "auto" }}>
          {hits.map((h) => (
            <li key={h.segment_id}>
              <div className="muted" style={{ fontSize: "0.85rem" }}>{h.source_title}{where({ page: h.page, slide: h.slide ?? null, t_ms: h.t_ms ?? null, section: h.section }, true)}</div>
              <div style={{ fontSize: "0.9rem" }}>{h.snippet.replace(/<\/?mark>/g, "").replace(/[\u0000-\u001f\u007f-\u009f]/g, "").slice(0, 300)}</div>
              <button type="button" className="link" onClick={() => onPick({ segment_id: h.segment_id, source_title: h.source_title, page: h.page })}>Usar este fragmento</button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
