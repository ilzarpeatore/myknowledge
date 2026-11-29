"use client";

import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";

type Status = { enabled: boolean; recovery_left: number; pending: boolean };
type Sess = { id: string; current: boolean; created_at: string; last_seen_at: string | null; user_agent: string | null; ip: string | null };

function device(ua: string | null): string {
  if (!ua) return "dispositivo desconocido";
  const os = /iPhone|iPad/.test(ua) ? "iPhone/iPad" : /Android/.test(ua) ? "Android" : /Mac OS/.test(ua) ? "Mac" : /Windows/.test(ua) ? "Windows" : /Linux/.test(ua) ? "Linux" : "";
  const br = /Edg\//.test(ua) ? "Edge" : /Firefox\//.test(ua) ? "Firefox" : /Chrome\//.test(ua) ? "Chrome" : /Safari\//.test(ua) ? "Safari" : "navegador";
  return os ? `${br} en ${os}` : br;
}

/** Where the account is signed in, and closing the other sessions. */
export function Sessions() {
  const [rows, setRows] = useState<Sess[] | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const load = useCallback(() => api<Sess[]>("/api/auth/sessions").then(setRows).catch(() => {}), []);
  useEffect(() => { load(); }, [load]);
  if (!rows) return null;
  return (
    <section className="card" style={{ marginTop: 12 }}>
      <h2 style={{ marginTop: 0 }}>Sesiones abiertas</h2>
      <ul>
        {rows.map((r) => (
          <li key={r.id}>
            {device(r.user_agent)}{r.ip ? ` · ${r.ip}` : ""} · última actividad {r.last_seen_at ? new Date(r.last_seen_at).toLocaleString("es-ES") : "—"}
            {r.current && <strong> (esta)</strong>}
          </li>
        ))}
      </ul>
      {rows.length > 1 && <button onClick={() => api<{ closed: number }>("/api/auth/sessions/close-others", { method: "POST" }).then((r) => { setMsg(`${r.closed} sesión(es) cerrada(s).`); load(); }).catch(() => setMsg("Error."))}>Cerrar las demás sesiones</button>}
      {msg && <p className="ok">{msg}</p>}
    </section>
  );
}

/** Second factor: a 6-digit code from an authenticator app at every login. */
export function TwoFactor() {
  const [st, setSt] = useState<Status | null>(null);
  const [setup, setSetup] = useState<{ secret: string; uri: string } | null>(null);
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [codes, setCodes] = useState<string[] | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const load = useCallback(() => api<Status>("/api/auth/2fa").then(setSt).catch(() => {}), []);
  useEffect(() => { load(); }, [load]);

  async function act<T>(fn: () => Promise<T>, ok: string, then?: (r: T) => void) {
    try { const r = await fn(); then?.(r); setMsg({ ok: true, text: ok }); setCode(""); setPassword(""); await load(); }
    catch (e) { setMsg({ ok: false, text: e instanceof ApiError ? e.message : "Error." }); }
  }
  const post = <T,>(path: string, body?: object) => api<T>(`/api/auth/2fa${path}`, { method: "POST", body: JSON.stringify(body ?? {}) });

  if (!st) return null;
  return (
    <section className="card">
      <h2 style={{ marginTop: 0 }}>Segundo factor al entrar</h2>
      {st.enabled ? (<>
        <p className="ok">Activado: al entrar se pide el código de tu app. Te quedan {st.recovery_left} código(s) de recuperación.</p>
        <label>Código actual de la app (o uno de recuperación)
          <input value={code} onChange={(e) => setCode(e.target.value)} autoComplete="one-time-code" />
        </label>
        <div className="row" style={{ justifyContent: "flex-start", gap: 8 }}>
          <button disabled={code.length < 6} onClick={() => act(() => post<{ recovery_codes: string[] }>("/recovery-codes", { code }), "Códigos nuevos: los anteriores ya no sirven.", (r) => setCodes(r.recovery_codes))}>Generar códigos de recuperación nuevos</button>
        </div>
        <details style={{ marginTop: 8 }}>
          <summary className="muted">Desactivarlo</summary>
          <label>Contraseña<input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" /></label>
          <button disabled={!password || code.length < 6} onClick={() => act(() => post("/disable", { password, code }), "Segundo factor desactivado.")}>Desactivar (con la contraseña y el código de arriba)</button>
        </details>
      </>) : !setup ? (<>
        <p className="muted">
          Con el segundo factor, además de la contraseña hace falta un código de 6 cifras que cambia cada 30 segundos en una app
          del móvil (Google Authenticator, Aegis, 1Password, Bitwarden…). Recomendado antes de abrir la app a internet o a más gente.
          El acceso de Claude por MCP no cambia: usa su propio token.
        </p>
        <button onClick={() => act(() => post<{ secret: string; uri: string }>("/setup"), "Añade la clave a tu app y escribe el código que muestra.", setSetup)}>Activar</button>
      </>) : (<>
        <ol>
          <li>En tu app de autenticación, añade una cuenta con esta clave (o abre el enlace desde el móvil):
            <div><code style={{ fontSize: "1.05rem", wordBreak: "break-all" }}>{setup.secret.match(/.{1,4}/g)?.join(" ")}</code></div>
            <a href={setup.uri}>Abrir en la app del móvil</a>
          </li>
          <li>Escribe el código de 6 cifras que muestra:
            <input value={code} onChange={(e) => setCode(e.target.value)} inputMode="numeric" autoComplete="one-time-code" />
          </li>
        </ol>
        <div className="row" style={{ justifyContent: "flex-start", gap: 8 }}>
          <button disabled={code.replace(/\D/g, "").length !== 6} onClick={() => act(() => post<{ recovery_codes: string[] }>("/enable", { code }), "Segundo factor activado. Las demás sesiones abiertas se han cerrado.", (r) => { setCodes(r.recovery_codes); setSetup(null); })}>Confirmar y activar</button>
          <button onClick={() => setSetup(null)}>Cancelar</button>
        </div>
      </>)}
      {msg && <p className={msg.ok ? "ok" : "error"}>{msg.text}</p>}
      {codes && (
        <div className="card" style={{ marginTop: 8 }}>
          <strong>Códigos de recuperación (solo se muestran ahora)</strong>
          <p className="muted">Guárdalos fuera del móvil (en papel o en tu gestor de contraseñas). Cada uno sirve una vez para entrar si pierdes el móvil.</p>
          <pre style={{ columns: 2 }}>{codes.join("\n")}</pre>
          <button onClick={() => setCodes(null)}>Ya los he guardado</button>
        </div>
      )}
    </section>
  );
}
