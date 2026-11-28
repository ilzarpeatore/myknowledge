"use client";

import { useCallback, useEffect, useState } from "react";
import { AuthorPicker } from "@/components/AuthorPicker";
import { api, ApiError } from "@/lib/api";
import type { Author } from "@/lib/authors";

type Speaker = {
  id: string;
  label: string;
  name: string | null;
  role: string | null;
  lines: number;
  origin: string;
  person: { id: string; name: string } | null;
  display: string;
};
type Estimate = {
  lines: number; calls: number; input_tokens: number; output_tokens: number;
  model: string | null; cost_usd: number | null;
};
type Out = { speakers: Speaker[]; estimate: Estimate; in_flight: boolean };

/** Who speaks in a recording with several voices: ask for them to be told apart (the
 *  cost is shown first), then name each voice and link it to an author. */
export function Speakers({ sourceId, versionId }: { sourceId: string; versionId: string }) {
  const [out, setOut] = useState<Out | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [edit, setEdit] = useState<Record<string, { name: string; role: string }>>({});

  const load = useCallback(async () => {
    const r = await api<Out>(`/api/sources/${sourceId}/versions/${versionId}/speakers`).catch(() => null);
    setOut(r);
    return r;
  }, [sourceId, versionId]);
  useEffect(() => { load(); }, [load]);
  // while it runs, look again every few seconds
  useEffect(() => {
    if (!out?.in_flight) return;
    const t = setTimeout(load, 4000);
    return () => clearTimeout(t);
  }, [out?.in_flight, load]);

  async function detect() {
    setBusy(true); setMsg(null);
    try {
      await api(`/api/sources/${sourceId}/versions/${versionId}/speakers`, { method: "POST" });
      setMsg({ ok: true, text: "Analizando quién habla; tardará un momento." });
      await load();
    } catch (e) {
      setMsg({ ok: false, text: e instanceof ApiError ? e.message : "No se pudo empezar." });
    } finally { setBusy(false); }
  }

  /** Link a voice to a person of Autores, creating that person if it is a new name. */
  async function link(s: Speaker, author: Author) {
    let id = author.id;
    if (!id) {
      try {
        id = (await api<{ id: string }>("/api/persons", {
          method: "POST",
          body: JSON.stringify({ name: author.name }),
        })).id;
      } catch (e) {
        setMsg({ ok: false, text: e instanceof ApiError ? e.message : "No se pudo crear el autor." });
        return;
      }
    }
    await save(s, { person_id: id, ...(s.name ? {} : { name: author.name }) });
  }

  async function save(s: Speaker, patch: { name?: string; role?: string; person_id?: string | null }) {
    setBusy(true); setMsg(null);
    try {
      const r = await api<{ speakers: Speaker[] }>(`/api/sources/${sourceId}/speakers/${s.id}`, {
        method: "PATCH",
        body: JSON.stringify(patch),
      });
      setOut((prev) => (prev ? { ...prev, speakers: r.speakers } : prev));
      setEdit((prev) => ({ ...prev, [s.id]: { name: "", role: "" } }));
      setMsg({ ok: true, text: "Guardado." });
    } catch (e) {
      setMsg({ ok: false, text: e instanceof ApiError ? e.message : "No se pudo guardar." });
    } finally { setBusy(false); }
  }

  if (!out) return <div className="card"><p className="muted" style={{ margin: 0 }}>Cargando…</p></div>;
  const { estimate, speakers } = out;
  if (!estimate.lines) {
    return (
      <div className="card">
        <p className="muted" style={{ margin: 0 }}>
          Para distinguir quién habla hace falta una transcripción con tiempos. Procesa el audio o
          el vídeo primero.
        </p>
      </div>
    );
  }
  return (
    <div className="card">
      {speakers.length === 0 ? (
        <>
          <p style={{ marginTop: 0 }}>
            Esta grabación está sin hablantes: cada línea se lee como si la dijera una sola
            persona. Se pueden distinguir leyendo la propia transcripción (preguntas y respuestas,
            saludos, quién explica y quién pregunta).
          </p>
          <p className="muted" style={{ fontSize: "0.9rem" }}>
            {estimate.lines} líneas · {estimate.calls} llamada(s) a {estimate.model ?? "la IA"} ·
            coste estimado {estimate.cost_usd != null ? `${estimate.cost_usd.toFixed(4)} $` : "desconocido"}.
            Las voces salen sin nombre: los pones tú.
          </p>
        </>
      ) : (
        <table>
          <thead><tr><th>Voz</th><th>Líneas</th><th>Nombre</th><th>Autor</th></tr></thead>
          <tbody>
            {speakers.map((s) => {
              const draft = edit[s.id] ?? { name: s.name ?? "", role: s.role ?? "" };
              return (
                <tr key={s.id}>
                  <td>
                    <span className="badge">{s.label}</span>
                    {s.role && <div className="muted" style={{ fontSize: "0.82rem" }}>{s.role}</div>}
                  </td>
                  <td>{s.lines}</td>
                  <td>
                    <form
                      className="row"
                      style={{ gap: 4, justifyContent: "flex-start" }}
                      onSubmit={(e) => { e.preventDefault(); save(s, { name: draft.name, role: draft.role }); }}
                    >
                      <input
                        value={draft.name}
                        placeholder="¿Quién es?"
                        maxLength={200}
                        onChange={(e) => setEdit((p) => ({ ...p, [s.id]: { ...draft, name: e.target.value } }))}
                        style={{ maxWidth: 200 }}
                      />
                      <button disabled={busy}>Guardar</button>
                    </form>
                  </td>
                  <td>
                    {s.person ? (
                      <span className="badge">
                        {s.person.name}{" "}
                        <button className="link" disabled={busy} onClick={() => save(s, { person_id: null })}>
                          quitar
                        </button>
                      </span>
                    ) : (
                      <AuthorPicker
                        value={[]}
                        single
                        placeholder="enlazar con un autor…"
                        onChange={(chosen) => { if (chosen[0]) link(s, chosen[0]); }}
                      />
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      <div className="row" style={{ justifyContent: "flex-start", gap: 8, marginTop: 10 }}>
        <button
          className={speakers.length ? "" : "primary"}
          disabled={busy || out.in_flight}
          onClick={detect}
        >
          {out.in_flight ? "Analizando…" : speakers.length ? "Volver a analizar" : "Distinguir quién habla"}
        </button>
        {speakers.length > 0 && (
          <span className="muted" style={{ fontSize: "0.85rem" }}>
            Los nombres que has puesto se conservan al volver a analizar.
          </span>
        )}
        {msg && <span className={msg.ok ? "ok" : "error"}>{msg.text}</span>}
      </div>
    </div>
  );
}
