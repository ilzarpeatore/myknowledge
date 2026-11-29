"use client";

import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError } from "@/lib/api";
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

const mb = (n: number) => (n < 1024 * 1024 ? `${Math.max(1, Math.round(n / 1024))} KB` : `${(n / 1024 / 1024).toFixed(n > 100 * 1024 * 1024 ? 0 : 1)} MB`);
const ROLE: Record<string, string> = { slides: "diapositivas", transcript: "transcripción", exercise: "ejercicio", notes: "apuntes", reading: "lectura", material: "" };

function allFiles(p: Plan): PlanFile[] {
  return [...p.materials, ...p.modules.flatMap((m) => m.lessons.flatMap((l) => l.files))];
}

/** A whole course from its folder: each folder a module, each file (or sub-folder)
 *  a lesson. First a preview of what it would create; then each file is uploaded on
 *  its own (a failure does not stop the rest, and a file already in the library is
 *  not stored twice) and the course is built with every file in its lesson. */
export function CourseImport({ onDone }: { onDone?: () => void }) {
  const folder = useRef<HTMLInputElement>(null);
  const [files, setFiles] = useState<Map<string, File> | null>(null);
  const [zip, setZip] = useState<File | null>(null);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [title, setTitle] = useState("");
  const [teacher, setTeacher] = useState("");
  const [branch, setBranch] = useState("");
  const [branches, setBranches] = useState<Discipline[]>([]);
  const [maxMb, setMaxMb] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<{ done: number; total: number; current: string } | null>(null);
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

  function reset() {
    setPlan(null); setBuilt(null); setFailed([]); setErr(null); setProgress(null);
  }

  async function pickFolder(list: FileList | null) {
    reset(); setZip(null);
    if (!list || !list.length) return;
    const map = new Map<string, File>();
    for (const f of Array.from(list)) map.set(f.webkitRelativePath || f.name, f);
    setFiles(map);
    setBusy(true);
    try {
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
    try {
      const body = new FormData();
      body.append("file", f);
      body.append("dry_run", "true");
      const r = await api<{ plan: Plan }>("/api/imports/course", { method: "POST", body });
      setPlan(r.plan); setTitle(r.plan.title);
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : "No se pudo leer el .zip.");
    } finally { setBusy(false); }
  }

  const tooBig = useMemo(
    () => (plan && maxMb ? allFiles(plan).filter((f) => f.size > maxMb * 1024 * 1024) : []),
    [plan, maxMb],
  );

  async function create() {
    if (!plan) return;
    setBusy(true); setErr(null); setFailed([]);
    const finalPlan = { ...plan, title: title.trim() || plan.title };
    try {
      if (zip) {
        setProgress({ done: 0, total: 1, current: "subiendo el .zip y creando el curso…" });
        const body = new FormData();
        body.append("file", zip);
        body.append("dry_run", "false");
        body.append("title", finalPlan.title);
        if (teacher.trim()) body.append("teacher", teacher.trim());
        if (branch) body.append("discipline_id", branch);
        const r = await api<Built & { failed: Failed[] }>("/api/imports/course", { method: "POST", body });
        setFailed(r.failed); setBuilt(r);
      } else if (files) {
        const list = allFiles(finalPlan);
        const sources: Record<string, string> = {};
        const bad: Failed[] = [];
        for (let i = 0; i < list.length; i++) {
          const f = list[i];
          setProgress({ done: i, total: list.length, current: f.name });
          const file = files.get(f.path);
          if (!file) { bad.push({ path: f.path, error: "no está en la carpeta" }); continue; }
          if (maxMb && file.size > maxMb * 1024 * 1024) { bad.push({ path: f.path, error: `supera ${maxMb} MB` }); continue; }
          const form = new FormData();
          form.append("file", file);
          form.append("title", f.source_title);
          form.append("section", "cursos");
          if (branch) form.append("disciplines", branch);
          if (teacher.trim()) form.append("authors", JSON.stringify([{ name: teacher.trim() }]));
          try {
            const r = await api<{ source: { id: string } }>("/api/sources", { method: "POST", body: form });
            sources[f.path] = r.source.id;
          } catch (e) {
            bad.push({ path: f.path, error: e instanceof ApiError ? e.message : "error de red" });
          }
        }
        setProgress({ done: list.length, total: list.length, current: "creando módulos y lecciones…" });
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
      onDone?.();
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : "No se pudo crear el curso.");
    } finally { setBusy(false); }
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
      {busy && !progress && <p className="muted">Leyendo…</p>}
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
                {ordered(branches).map(({ d, depth }) => <option key={d.id} value={d.id}>{" ".repeat(depth * 2)}{d.name}</option>)}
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
              Crear el curso y subir {plan.counts.files - tooBig.length} archivo(s)
            </button>
          </p>
        </>
      )}

      {progress && !built && (
        <div style={{ marginTop: 10 }}>
          <div className="muted" style={{ fontSize: "0.85rem" }}>
            {progress.total > 1 ? `${progress.done} de ${progress.total} · ` : ""}{progress.current}
          </div>
          <div style={{ background: "var(--border)", borderRadius: 4, height: 8, marginTop: 4 }}>
            <div style={{ width: `${Math.round((100 * progress.done) / Math.max(progress.total, 1))}%`, background: "var(--accent)", height: 8, borderRadius: 4 }} />
          </div>
          <p className="muted" style={{ fontSize: "0.85rem" }}>No cierres la página mientras se suben los archivos.</p>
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
