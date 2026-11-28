"use client";

import { useEffect, useRef, useState } from "react";
import { ConceptInput, type ConceptRef } from "@/components/ConceptInput";
import { api, ApiError } from "@/lib/api";
import { CLAIM_TYPES } from "@/lib/knowledge";

/** Make a claim from a search result right there: select the exact words in the
 *  fragment (they become the citation), choose the concept (or type a new one). */
export function ClaimFromFragment({ segmentId, onDone }: { segmentId: string; onDone: (msg: string) => void }) {
  const [text, setText] = useState<string | null>(null);
  const [quote, setQuote] = useState("");
  const [claim, setClaim] = useState("");
  const [type, setType] = useState("reported_fact");
  const [concept, setConcept] = useState<ConceptRef | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => { api<{ text: string }>(`/api/segments/${segmentId}`).then((s) => setText(s.text)).catch(() => setText("")); }, [segmentId]);
  const takeSelection = () => {
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || !box.current?.contains(sel.anchorNode)) return;
    const t = sel.toString().trim();
    if (t) { setQuote(t); if (!claim) setClaim(t); }
  };
  async function save(e: React.FormEvent) {
    e.preventDefault();
    if (!concept) { setErr("Elige o escribe un concepto."); return; }
    try {
      await api("/api/claims", { method: "POST", body: JSON.stringify({
        text: claim, claim_type: type, entities: [concept.id ? { id: concept.id } : { name: concept.name }],
        evidence: [{ segment_id: segmentId, quote }],
      }) });
      onDone(`Afirmación guardada en «${concept.name}».`);
    } catch (x) { setErr(x instanceof ApiError ? x.message : "No se pudo guardar."); }
  }
  if (text === null) return <p className="muted">Cargando el fragmento…</p>;
  return (
    <form onSubmit={save} className="card" style={{ marginTop: 8 }}>
      <p className="muted" style={{ margin: "0 0 4px" }}>Selecciona con el ratón la frase exacta que quieres citar:</p>
      <div ref={box} onMouseUp={takeSelection} onKeyUp={takeSelection} className="fragment-text">{text}</div>
      <label>Cita literal
        <textarea rows={2} value={quote} onChange={(e) => setQuote(e.target.value)} required style={{ width: "100%" }} />
      </label>
      <label>Concepto</label>
      <ConceptInput value={concept} onChange={setConcept} />
      <label>Afirmación (con tus palabras)
        <input value={claim} onChange={(e) => setClaim(e.target.value)} required maxLength={2000} />
      </label>
      <label>Tipo
        <select value={type} onChange={(e) => setType(e.target.value)} style={{ display: "block" }}>
          {Object.entries(CLAIM_TYPES).filter(([k]) => k !== "ai_inference").map(([k, l]) => <option key={k} value={k}>{l}</option>)}
        </select>
      </label>
      <div className="row" style={{ justifyContent: "flex-start", gap: 8, marginTop: 8 }}>
        <button className="primary" disabled={!quote.trim() || !claim.trim()}>Guardar afirmación</button>
        {err && <span className="error">{err}</span>}
      </div>
    </form>
  );
}
