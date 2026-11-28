"use client";

import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";

export type Contact = {
  email: string | null;
  source: "environment" | "app" | null;
  editable: boolean;
  updated_at: string | null;
};

export function loadContact() {
  return api<Contact>("/api/settings/contact");
}

/** The contact address Crossref, PubMed and Unpaywall ask for. It is never taken
 *  from your account: you type it, knowing those three services receive it, and you
 *  can remove it whenever you want. If the server's .env sets one, that one wins. */
export function ContactEmail({ onChange }: { onChange?: (c: Contact) => void }) {
  const [c, setC] = useState<Contact | null>(null);
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const load = useCallback(async () => {
    const r = await loadContact().catch(() => null);
    setC(r);
    if (r) onChange?.(r);
  }, [onChange]);
  useEffect(() => { load(); }, [load]);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true); setMsg(null);
    try {
      const r = await api<Contact>("/api/settings/contact", {
        method: "PUT",
        body: JSON.stringify({ email: value.trim() }),
      });
      setC(r); setValue(""); onChange?.(r);
      setMsg({ ok: true, text: "Guardada. Ya se puede buscar la copia gratuita de un estudio." });
    } catch (e2) {
      setMsg({ ok: false, text: e2 instanceof ApiError ? e2.message : "No se pudo guardar." });
    } finally { setBusy(false); }
  }

  async function clear() {
    if (!confirm("¿Quitar la dirección? Dejará de enviarse y no se podrá buscar el PDF de acceso abierto.")) return;
    setBusy(true); setMsg(null);
    try {
      const r = await api<Contact>("/api/settings/contact", { method: "DELETE" });
      setC(r); onChange?.(r);
      setMsg({ ok: true, text: "Quitada." });
    } catch (e) {
      setMsg({ ok: false, text: e instanceof ApiError ? e.message : "No se pudo quitar." });
    } finally { setBusy(false); }
  }

  if (!c) return null;
  return (
    <div>
      <h3 style={{ marginTop: 0 }}>Dirección de contacto para los buscadores de estudios</h3>
      <p className="muted" style={{ marginTop: 0 }}>
        Crossref, PubMed y Unpaywall piden una dirección de correo para avisarte si algo va mal
        con tus consultas; Unpaywall no responde sin ella, así que sin dirección no se puede
        buscar la copia gratuita de un artículo. Se envía <strong>solo a esos tres</strong> y
        solo cuando buscas o pides un DOI. No se coge de ningún sitio: la escribes tú.
      </p>
      {c.email ? (
        <div className="row" style={{ justifyContent: "flex-start", gap: 8 }}>
          <span className="badge">{c.email}</span>
          <span className="muted" style={{ fontSize: "0.85rem" }}>
            {c.source === "environment"
              ? "la pone el servidor (KOS_CROSSREF_MAILTO en su .env)"
              : "guardada desde aquí"}
          </span>
          {c.editable && <button disabled={busy} onClick={clear}>Quitar</button>}
        </div>
      ) : (
        <form className="row" style={{ justifyContent: "flex-start", gap: 6 }} onSubmit={save}>
          <input
            type="email"
            placeholder="tu@correo.example"
            value={value}
            maxLength={254}
            required
            onChange={(e) => setValue(e.target.value)}
            style={{ maxWidth: 280 }}
          />
          <button className="primary" disabled={busy || !value.trim()}>Guardar</button>
        </form>
      )}
      {msg && <p className={msg.ok ? "ok" : "error"} style={{ marginBottom: 0 }}>{msg.text}</p>}
    </div>
  );
}

/** One line telling you the address is missing, with a link to set it. Shown where
 *  it gets in the way (the open-access button, the study search). */
export function ContactMissing({ what }: { what: string }) {
  const [c, setC] = useState<Contact | null>(null);
  useEffect(() => { loadContact().then(setC).catch(() => {}); }, []);
  if (!c || c.email) return null;
  return (
    <p className="muted" style={{ fontSize: "0.85rem", marginBottom: 0 }}>
      {what} necesita una dirección de contacto (la piden ellos).{" "}
      <a href="/ai#contacto">Ponla en la página IA</a>; se envía solo a los buscadores.
    </p>
  );
}
