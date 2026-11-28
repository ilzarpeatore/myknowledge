"use client";

import Link from "next/link";
import { useState } from "react";
import { ContactMissing } from "@/components/ContactEmail";
import { api, ApiError } from "@/lib/api";
import type { OpenAccess } from "@/lib/evidence";

const VERSION: Record<string, string> = {
  publishedVersion: "versión publicada",
  acceptedVersion: "versión aceptada (sin maquetar)",
  submittedVersion: "versión enviada (preprint)",
};
const HOST: Record<string, string> = { publisher: "la editorial", repository: "un repositorio" };

/** Looks for a free legal copy of the article (Unpaywall, by its DOI) and, if there
 *  is one, downloads it into the library linked to this study. */
export function OpenAccessPdf({
  studyId,
  hasSources,
  onDone,
}: {
  studyId: string;
  hasSources: boolean;
  onDone?: () => void;
}) {
  const [oa, setOa] = useState<OpenAccess | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string; sourceId?: string } | null>(null);

  async function look() {
    setBusy(true); setMsg(null);
    try {
      setOa(await api<OpenAccess>(`/api/publications/${studyId}/open-access`));
    } catch (e) {
      setMsg({ ok: false, text: e instanceof ApiError ? e.message : "No se pudo consultar." });
    } finally { setBusy(false); }
  }

  async function download() {
    setBusy(true); setMsg(null);
    try {
      const r = await api<{ source_id: string; duplicate: boolean }>(
        `/api/publications/${studyId}/open-access/download`,
        { method: "POST", body: JSON.stringify({}) },
      );
      setMsg({
        ok: true,
        text: r.duplicate ? "Ese PDF ya estaba en la biblioteca." : "PDF descargado y vinculado.",
        sourceId: r.source_id,
      });
      onDone?.();
    } catch (e) {
      setMsg({ ok: false, text: e instanceof ApiError ? e.message : "No se pudo descargar." });
    } finally { setBusy(false); }
  }

  return (
    <div className="card" style={{ marginBottom: 10 }}>
      <div className="row" style={{ justifyContent: "flex-start", gap: 8 }}>
        <button disabled={busy} onClick={look}>
          {oa ? "Volver a consultar" : "¿Hay una copia gratuita?"}
        </button>
        {oa?.pdf_url && (
          <button className="primary" disabled={busy} onClick={download}>
            {hasSources ? "Descargar el PDF otra vez" : "Descargar el PDF a la biblioteca"}
          </button>
        )}
        <span className="muted" style={{ fontSize: "0.85rem" }}>
          Se consulta Unpaywall enviando solo el DOI.
        </span>
      </div>
      <ContactMissing what="Unpaywall" />
      {oa && (
        <p className="muted" style={{ marginBottom: 0, fontSize: "0.9rem" }}>
          {oa.is_oa ? (
            <>
              Acceso abierto en {HOST[oa.host ?? ""] ?? oa.host ?? "un servidor"}
              {oa.version ? ` · ${VERSION[oa.version] ?? oa.version}` : ""}
              {oa.license ? ` · licencia ${oa.license}` : ""}
              {!oa.pdf_url && oa.landing_url && (
                <>
                  {" "}· no da un PDF directo:{" "}
                  <a href={oa.landing_url} target="_blank" rel="noopener noreferrer">
                    abrir la página del artículo
                  </a>
                </>
              )}
            </>
          ) : (
            "Unpaywall no conoce ninguna copia gratuita legal de este artículo."
          )}
        </p>
      )}
      {msg && (
        <p className={msg.ok ? "ok" : "error"} style={{ marginBottom: 0 }}>
          {msg.text} {msg.sourceId && <Link href={`/sources/${msg.sourceId}`}>abrir el documento</Link>}
        </p>
      )}
    </div>
  );
}
