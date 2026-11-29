"use client";

import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError, CANCELLED, upload } from "@/lib/api";
import { loadDisciplines, ordered, type Discipline } from "@/lib/disciplines";

type PlanFile = { path: string; name: string; kind: string; size: number; role: string; source_title: string };
type Plan = {
  title: string;
  modules: { title: string; lessons: { title: string; files: PlanFile[] }[] }[];
  materials: PlanFile[];
  unsupported: string[];
  ignored: string[];
  counts: { modules: number; lessons: number; files: number; bytes: number; media_files: number; media_bytes: number };
};
type Built = { course_id: string; title: string; modules: number; lessons: number; materials_linked: number; files_missing: number };
type Failed = { path: string; error: string };
type Sent = { bytes: number; total: number; done: number; files: number; label: string; since: number };

/** Files travel several at a time. A single TCP connection to the server tops out
 *  around 6 Mbps on a home line with packet loss, while four at once reached 15
 *  (measured against the VPS): the limit is the stream, not the line. */
const AT_ONCE = 4;

const mb = (n: number) => (n < 1024 * 1024 ? `${Math.max(1, Math.round(n / 1024))} KB` : `${(n / 1024 / 1024).toFixed(n > 100 * 1024 * 1024 ? 0 : 1)} MB`);
const ROLE: Record<string, string> = { slides: "diapositivas", transcript: "transcripción", exercise: "ejercicio", notes: "apuntes", reading: "lectura", material: "" };

function allFiles(p: Plan): PlanFile[] {
  return [...p.materials, ...p.modules.flatMap((m) => m.lessons.flatMap((l) => l.files))];
}

/** "14.8 Mbps · quedan 18 min", from the bytes sent so far. */
function rate(s: Sent): string {
  const secs = (Date.now() - s.since) / 1000;
  if (secs < 2 || s.bytes <= 0) return "";
  const perSec = s.bytes / secs;
  const left = Math.max(0, s.total - s.bytes) / perSec;
  const when = left < 90 ? `${Math.ceil(left)} s` : `${Math.ceil(left / 60)} min`;
  return `${((perSec * 8) / 1e6).toFixed(1)} Mbps · quedan ${when}`;
}

/** Progress events arrive dozens of times a second from every upload at once, and
 *  the screen needs a handful. Call with `true` for a state that must be painted. */
function paced(apply: () => void, ms = 150) {
  let last = 0;
  return (force = false) => {
    const now = Date.now();
    if (!force && now - last < ms) return;
    last = now;
    apply();
  };
}

/** Run `each` over the items, `n` of them at a time. */
async function inParallel<T>(items: T[], n: number, each: (item: T) => Promise<void>) {
  let next = 0;
  await Promise.all(
    Array.from({ length: Math.min(n, items.length) }, async () => {
      for (let i = next++; i < items.length; i = next++) await each(items[i]);
    }),
  );
}

/** A whole course from its folder: each folder a module, each file (or sub-folder)
 *  a lesson. First a preview of what it would create; then the files are uploaded
 *  several at a time (a failure does not stop the rest, and a file already in the
 *  library is not stored twice) and the course is built with every file in its
 *  lesson. From a .zip the preview uploads it once and the server keeps it, so
 *  creating the course afterwards sends nothing but its id. */
export function CourseImport({ onDone }: { onDone?: () => void }) {
  const folder = useRef<HTMLInputElement>(null);
  const stop = useRef<AbortController | null>(null);
  const [files, setFiles] = useState<Map<string, File> | null>(null);
  const [zip, setZip] = useState<File | null>(null);
  const [heldId, setHeldId] = useState<string | null>(null);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [title, setTitle] = useState("");
  const [teacher, setTeacher] = useState("");
  const [branch, setBranch] = useState("");
  const [branches, setBranches] = useState<Discipline[]>([]);
  const [maxMb, setMaxMb] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState<Sent | null>(null);
  const [failed, setFailed] = useState<Failed[]>([]);
  const [built, setBuilt] = useState<Built | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    // the folder picker is a non-standard attribute React does not know
    folder.current?.setAttribute("webkitdirectory", "");
    folder.current?.setAttribute("directory", "");
    loadDisciplines().then(setBranches).catch(() => {});
    api<{ max_upload_mb: number }>("/api/status").then((s) => setMaxMb(s.max_upload_mb)).catch(() => {});
  }, []);

  // A half-finished upload must not keep going once the form is gone.
  useEffect(() => () => stop.current?.abort(), []);

  function reset() {
    setPlan(null); setBuilt(null); setFailed([]); setErr(null); setSent(null); setHeldId(null);
  }

  function fresh(): AbortController {
    stop.current?.abort();
    const ctrl = new AbortController();
    stop.current = ctrl;
    return ctrl;
  }

  /** Progress for a single upload: the controller to cancel it and a byte reporter. */
  function oneFile(label: string, total: number): [AbortController, (loaded: number) => void] {
    const ctrl = fresh();
    const since = Date.now();
    let bytes = 0;
    const push = paced(() => setSent({ bytes, total, done: 0, files: 1, label, since }));
    push(true);
    return [ctrl, (loaded) => { bytes = Math.min(loaded, total); push(loaded >= total); }];
  }

  async function pickFolder(list: FileList | null) {
    reset(); setZip(null);
    if (!list || !list.length) return;
    const map = new Map<string, File>();
    for (const f of Array.from(list)) map.set(f.webkitRelativePath || f.name, f);
    setFiles(map);
    setBusy(true);
    try {
      // Only names and sizes travel: the preview of a folder costs no upload.
      const p = await api<Plan>("/api/courses/import/plan", {
        method: "POST",
        body: JSON.stringify({ paths: [...map].map(([path, f]) => ({ path, size: f.size })) }),
      });
      setPlan(p); setTitle(p.title);
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : "No se pudo leer la carpeta.");
    } finally { setBusy(false); }
  }

  async function pickZip(f: File | null) {
    reset(); setFiles(null);
    if (!f) return;
    setZip(f);
    setBusy(true);
    const [ctrl, onBytes] = oneFile("subiendo el .zip para leerlo", f.size);
    try {
      const body = new FormData();
      body.append("file", f);
      body.append("dry_run", "true");
      const r = await upload<{ plan: Plan; held_id: string | null }>("/api/imports/course", body, {
        signal: ctrl.signal,
        onProgress: (p) => onBytes(p.loaded),
      });
      setPlan(r.plan); setTitle(r.plan.title); setHeldId(r.held_id);
    } catch (e) {
      const cancelled = e instanceof ApiError && e.message === CANCELLED;
      setErr(cancelled ? "Subida cancelada." : e instanceof ApiError ? e.message : "No se pudo leer el .zip.");
      setZip(null);
    } finally { setBusy(false); setSent(null); }
  }

  const tooBig = useMemo(
    () => (plan && maxMb ? allFiles(plan).filter((f) => f.size > maxMb * 1024 * 1024) : []),
    [plan, maxMb],
  );

  async function createFromZip(finalPlan: Plan) {
    const body = new FormData();
    body.append("dry_run", "false");
    body.append("title", finalPlan.title);
    if (teacher.trim()) body.append("teacher", teacher.trim());
    if (branch) body.append("discipline_id", branch);
    if (heldId) {
      // The server still has the .zip from the preview: nothing to upload again.
      setSent({ bytes: 0, total: 0, done: 0, files: 0, label: "creando el curso con el .zip que ya está en el servidor…", since: Date.now() });
      body.append("held_id", heldId);
      try {
        const r = await api<Built & { failed: Failed[] }>("/api/imports/course", { method: "POST", body });
        setFailed(r.failed); setBuilt(r); setHeldId(null);
        return;
      } catch (e) {
        if (!(e instanceof ApiError) || e.status !== 410) throw e;
        setHeldId(null); // swept or lost: upload it again below
        body.delete("held_id");
      }
    }
    if (!zip) throw new ApiError(0, "vuelve a elegir el .zip");
    body.append("file", zip);
    const [ctrl, onBytes] = oneFile("subiendo el .zip y creando el curso", zip.size);
    const r = await upload<Built & { failed: Failed[] }>("/api/imports/course", body, {
      signal: ctrl.signal,
      onProgress: (p) => onBytes(p.loaded),
    });
    setFailed(r.failed); setBuilt(r);
  }

  async function createFromFolder(finalPlan: Plan, have: Map<string, File>) {
    const list = allFiles(finalPlan);
    const sources: Record<string, string> = {};
    const bad: Failed[] = [];
    const ctrl = fresh();
    const since = Date.now();
    const loaded = new Map<string, number>();
    const total = list.reduce((a, f) => a + f.size, 0);
    let done = 0;
    let label = list[0]?.name ?? "";
    const show = paced(() => setSent({
      bytes: [...loaded.values()].reduce((a, b) => a + b, 0),
      total, done, files: list.length, label, since,
    }));
    show(true);

    await inParallel(list, AT_ONCE, async (f) => {
      if (ctrl.signal.aborted) return;
      const file = have.get(f.path);
      const settle = () => { loaded.set(f.path, file?.size ?? 0); done++; label = f.name; show(true); };
      if (!file) { bad.push({ path: f.path, error: "no está en la carpeta" }); settle(); return; }
      if (maxMb && file.size > maxMb * 1024 * 1024) {
        bad.push({ path: f.path, error: `supera ${maxMb} MB` }); settle(); return;
      }
      const form = new FormData();
      form.append("file", file);
      form.append("title", f.source_title);
      form.append("section", "cursos");
      if (branch) form.append("disciplines", branch);
      if (teacher.trim()) form.append("authors", JSON.stringify([{ name: teacher.trim() }]));
      try {
        const r = await upload<{ source: { id: string } }>("/api/sources", form, {
          signal: ctrl.signal,
          onProgress: (p) => { loaded.set(f.path, Math.min(p.loaded, file.size)); show(); },
        });
        sources[f.path] = r.source.id;
      } catch (e) {
        if (!(e instanceof ApiError) || e.message !== CANCELLED) {
          bad.push({ path: f.path, error: e instanceof ApiError ? e.message : "error de red" });
        }
      }
      settle();
    });
    if (ctrl.signal.aborted) throw new ApiError(0, CANCELLED);

    label = "creando módulos y lecciones…";
    show(true);
    const r = await api<Built>("/api/courses/import/build", {
      method: "POST",
      body: JSON.stringify({
        plan: finalPlan, sources,
        teacher: teacher.trim() ? { name: teacher.trim() } : null,
        discipline_id: branch || null,
      }),
    });
    setFailed(bad); setBuilt(r);
  }

  async function create() {
    if (!plan) return;
    setBusy(true); setErr(null); setFailed([]);
    const finalPlan = { ...plan, title: title.trim() || plan.title };
    try {
      if (zip) await createFromZip(finalPlan);
      else if (files) await createFromFolder(finalPlan, files);
      onDone?.();
    } catch (e) {
      const cancelled = e instanceof ApiError && e.message === CANCELLED;
      setErr(cancelled ? "Subida cancelada: el curso no se ha creado." : e instanceof ApiError ? e.message : "No se pudo crear el curso.");
    } finally { setBusy(false); setSent(null); }
  }

  return (
    <div className="card">
      <p style={{ marginTop: 0 }}>
        Elige la carpeta del curso tal como la tienes en tu ordenador: cada carpeta es un
        módulo y cada archivo (o subcarpeta, con sus diapositivas, vídeo y apuntes) una lección.
        Los números del principio («01 », «Módulo 3 - ») ordenan pero no salen en los títulos.
      </p>
      <div className="row" style={{ justifyContent: "flex-start", gap: 12 }}>
        <label style={{ margin: 0 }}>
          <span className="muted" style={{ fontSize: "0.85rem", display: "block" }}>Una carpeta (ordenador)</span>
          <input ref={folder} type="file" multiple disabled={busy} onChange={(e) => pickFolder(e.target.files)} />
        </label>
        <label style={{ margin: 0 }}>
          <span className="muted" style={{ fontSize: "0.85rem", display: "block" }}>o un .zip de la carpeta (también en el móvil)</span>
          <input type="file" accept=".zip,application/zip" disabled={busy} onChange={(e) => pickZip(e.target.files?.[0] ?? null)} />
        </label>
      </div>
      <p className="muted" style={{ fontSize: "0.85rem", marginBottom: 0 }}>
        En el ordenador, elige la carpeta: la vista previa es inmediata y los archivos suben
        de {AT_ONCE} en {AT_ONCE}, bastante más rápido. El .zip hay que subirlo entero antes
        de poder verla.
      </p>
      {err && <p className="error">{err}</p>}

      {plan && !built && (
        <>
          <p style={{ marginBottom: 4 }}>
            <strong>{plan.counts.modules} módulo(s), {plan.counts.lessons} lección(es), {plan.counts.files} archivo(s)</strong>
            {" "}· {mb(plan.counts.bytes)}
            {plan.counts.media_files > 0 && <> · {plan.counts.media_files} audio/vídeo ({mb(plan.counts.media_bytes)}) que se transcribirán en el servidor</>}
          </p>
          {plan.counts.media_files > 0 && (
            <p className="muted" style={{ marginTop: 0, fontSize: "0.85rem" }}>
              Transcribir lleva tiempo: en el servidor, una hora de clase tarda unos 25-50 minutos. Se
              hace en segundo plano; puedes ir usando el curso mientras.
            </p>
          )}
          {(plan.unsupported.length > 0 || tooBig.length > 0) && (
            <p className="muted" style={{ fontSize: "0.85rem" }}>
              Se quedan fuera: {[...plan.unsupported.map((p) => p.split("/").pop()), ...tooBig.map((f) => `${f.name} (más de ${maxMb} MB)`)].slice(0, 8).join(", ")}
              {plan.unsupported.length + tooBig.length > 8 ? "…" : ""}
            </p>
          )}
          <div className="row" style={{ justifyContent: "flex-start", gap: 8 }}>
            <label style={{ margin: 0, flex: "1 1 220px" }}>Título del curso
              <input value={title} maxLength={300} onChange={(e) => setTitle(e.target.value)} />
            </label>
            <label style={{ margin: 0, flex: "1 1 180px" }}>Profesor (opcional)
              <input value={teacher} maxLength={300} placeholder="Nombre" onChange={(e) => setTeacher(e.target.value)} />
            </label>
            <label style={{ margin: 0, flex: "1 1 180px" }}>Rama (opcional)
              <select value={branch} onChange={(e) => setBranch(e.target.value)} style={{ width: "100%" }}>
                <option value="">—</option>
                {ordered(branches).map(({ d, depth }) => <option key={d.id} value={d.id}>{" ".repeat(depth * 2)}{d.name}</option>)}
              </select>
            </label>
          </div>
          <details open={plan.counts.lessons <= 30} style={{ marginTop: 10 }}>
            <summary>Ver la estructura</summary>
            <ol style={{ paddingLeft: 20 }}>
              {plan.modules.map((m, mi) => (
                <li key={mi}>
                  <strong>{m.title}</strong>
                  <ol>
                    {m.lessons.map((l, li) => (
                      <li key={li}>
                        {l.title}
                        <span className="muted" style={{ fontSize: "0.82rem" }}>
                          {" "}— {l.files.map((f) => f.name + (ROLE[f.role] ? ` (${ROLE[f.role]})` : "")).join(", ")}
                        </span>
                      </li>
                    ))}
                  </ol>
                </li>
              ))}
            </ol>
            {plan.materials.length > 0 && (
              <p className="muted" style={{ fontSize: "0.85rem" }}>Material de todo el curso: {plan.materials.map((f) => f.name).join(", ")}</p>
            )}
          </details>
          <p style={{ marginBottom: 0 }}>
            <button className="primary" disabled={busy} onClick={create}>
              {heldId
                ? `Crear el curso con el .zip ya subido (${plan.counts.files - tooBig.length} archivo(s))`
                : `Crear el curso y subir ${plan.counts.files - tooBig.length} archivo(s)`}
            </button>
          </p>
        </>
      )}

      {sent && !built && (
        <div style={{ marginTop: 10 }}>
          <div className="muted" style={{ fontSize: "0.85rem" }}>
            {sent.files > 1 ? `${sent.done} de ${sent.files} archivos · ` : ""}{sent.label}
          </div>
          {sent.total > 0 && (
            <>
              <div style={{ background: "var(--border)", borderRadius: 4, height: 8, marginTop: 4 }}>
                <div style={{ width: `${Math.round((100 * sent.bytes) / Math.max(sent.total, 1))}%`, background: "var(--accent)", height: 8, borderRadius: 4, transition: "width .2s" }} />
              </div>
              <div className="muted" style={{ fontSize: "0.85rem" }}>
                {mb(sent.bytes)} de {mb(sent.total)}{rate(sent) && ` · ${rate(sent)}`}
              </div>
            </>
          )}
          <p className="muted" style={{ fontSize: "0.85rem" }}>
            No cierres la página mientras se suben los archivos.{" "}
            <button onClick={() => stop.current?.abort()} style={{ padding: "2px 8px" }}>Cancelar</button>
          </p>
        </div>
      )}

      {built && (
        <p className="ok" style={{ marginBottom: 0 }}>
          Curso «{built.title}» creado: {built.modules} módulo(s), {built.lessons} lección(es) y {built.materials_linked} archivo(s) en su sitio.{" "}
          <Link href={`/learning/courses/${built.course_id}`}>Abrir el curso</Link>. Los documentos se procesan en segundo plano.
        </p>
      )}
      {failed.length > 0 && (
        <div className="error" style={{ fontSize: "0.9rem" }}>
          No se pudieron subir {failed.length}:
          <ul>{failed.slice(0, 20).map((f) => <li key={f.path}>{f.path.split("/").pop()}: {f.error}</li>)}</ul>
          El curso ya está creado sin ellos: súbelos desde la Biblioteca y asócialos a su lección en la página del curso.
        </div>
      )}
    </div>
  );
}
