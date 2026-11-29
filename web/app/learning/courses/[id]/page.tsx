"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Header } from "@/components/Header";
import { ModuleQuizzes } from "@/components/ModuleQuizzes";
import { api, ApiError } from "@/lib/api";
import { Bar, STATUS, hours, type Course } from "@/lib/learning";
import type { QuizSummary } from "@/lib/study";
import { useMe } from "@/lib/useMe";

type Material = { id: string; source_id: string; title: string; role: string; status: string; lesson_id: string | null };
type LessonProgressT = { status: string; time_spent_minutes: number; has_notes: boolean; understanding: number | null };
type LessonT = {
  id: string; title: string; duration_minutes: number | null; url: string | null;
  progress: LessonProgressT;
  materials: Material[];
};
type ModuleT = { id: string; title: string; lessons: LessonT[] };
type Detail = Course & { modules: ModuleT[]; materials: Material[] };
type Concept = { id: string; slug: string; name: string; claims: number; lessons: string[] };
type SourceLite = { id: string; title: string };

const LESSON_STATUS: Record<string, string> = { not_started: "Sin empezar", in_progress: "En curso", completed: "Completada" };
/** A material is text to cite only once the server has read (or transcribed) it, and
 *  that runs in the background for hours on a big course. Saying so beats silence. */
const MAT_STATUS: Record<string, string> = { uploaded: "en cola", processing: "procesando…", failed: "falló", archived: "archivado" };
const CONCEPTS_SHOWN = 20;

export default function CoursePage() {
  const user = useMe();
  const { id } = useParams<{ id: string }>();
  const [c, setC] = useState<Detail | null>(null);
  const [concepts, setConcepts] = useState<Concept[]>([]);
  const [quizzes, setQuizzes] = useState<QuizSummary[]>([]);
  const [sources, setSources] = useState<SourceLite[] | null>(null);
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [placed, setPlaced] = useState(false);
  const [editing, setEditing] = useState(false);
  const [allConcepts, setAllConcepts] = useState(false);
  const [newModule, setNewModule] = useState("");
  const [newLesson, setNewLesson] = useState<Record<string, string>>({});
  const [mat, setMat] = useState({ source_id: "", lesson_id: "" });
  const [openNotes, setOpenNotes] = useState<string | null>(null);
  const [notes, setNotes] = useState("");
  const [notesBusy, setNotesBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const loadQuizzes = useCallback(
    () => api<QuizSummary[]>(`/api/quizzes?course_id=${id}`).then(setQuizzes).catch(() => {}),
    [id],
  );
  const load = useCallback(async () => {
    const [d, k] = await Promise.all([
      api<Detail>(`/api/courses/${id}`),
      api<Concept[]>(`/api/courses/${id}/concepts`),
    ]);
    setC(d); setConcepts(k);
  }, [id]);

  useEffect(() => {
    if (!user) return;
    load().catch(() => setMsg({ ok: false, text: "Curso no encontrado." }));
    loadQuizzes();
  }, [user, load, loadQuizzes]);

  // Only while one is being written: no timer on a page that is just being read.
  useEffect(() => {
    if (!quizzes.some((q) => q.status === "generating")) return;
    const t = setInterval(loadQuizzes, 3000);
    return () => clearInterval(t);
  }, [quizzes, loadQuizzes]);

  // The library is only needed to fill the "associate a material" picker.
  useEffect(() => {
    if (!editing || sources) return;
    api<{ items: SourceLite[] }>("/api/sources?limit=200").then((r) => setSources(r.items)).catch(() => setSources([]));
  }, [editing, sources]);

  const lessons = useMemo(() => (c ? c.modules.flatMap((m) => m.lessons) : []), [c]);
  /** Counted here, not asked for again: a checkbox must not cost a reload of 98 lessons. */
  const stats = useMemo(() => {
    const done = lessons.filter((l) => l.progress.status === "completed").length;
    return {
      total: lessons.length,
      done,
      minutes: lessons.reduce((a, l) => a + l.progress.time_spent_minutes, 0),
      percent: lessons.length ? Math.round((100 * done) / lessons.length) : 0,
      next: lessons.find((l) => l.progress.status !== "completed") ?? null,
    };
  }, [lessons]);
  const quizzesOf = useMemo(() => {
    const g: Record<string, QuizSummary[]> = {};
    for (const q of quizzes) {
      const k = q.module_id;
      if (!k) continue;
      if (!g[k]) g[k] = [];
      g[k].push(q);
    }
    return g;
  }, [quizzes]);

  // Opens the module you would continue in, and nothing else.
  useEffect(() => {
    if (!c || placed) return;
    setPlaced(true);
    const next = c.modules.flatMap((m) => m.lessons).find((l) => l.progress.status !== "completed");
    const m = next && c.modules.find((mm) => mm.lessons.some((l) => l.id === next.id));
    if (m) setOpen(new Set([m.id]));
  }, [c, placed]);

  async function act(fn: () => Promise<unknown>, ok?: string) {
    try { await fn(); if (ok) setMsg({ ok: true, text: ok }); await load(); }
    catch (err) { setMsg({ ok: false, text: err instanceof ApiError ? err.message : "Error." }); }
  }

  /** Apply a change to the one row it touched. */
  function patch(lessonId: string, p: Partial<LessonProgressT>) {
    setC((prev) => prev && ({
      ...prev,
      modules: prev.modules.map((m) => ({
        ...m,
        lessons: m.lessons.map((l) => (l.id === lessonId ? { ...l, progress: { ...l.progress, ...p } } : l)),
      })),
    }));
  }

  /** True when the server took it. */
  async function progress(lessonId: string, body: object, optimistic?: Partial<LessonProgressT>) {
    if (optimistic) patch(lessonId, optimistic);
    try {
      const r = await api<LessonProgressT>(`/api/lessons/${lessonId}/progress`, { method: "PUT", body: JSON.stringify(body) });
      patch(lessonId, { status: r.status, time_spent_minutes: r.time_spent_minutes, has_notes: r.has_notes, understanding: r.understanding });
      return true;
    } catch (err) {
      setMsg({ ok: false, text: err instanceof ApiError ? err.message : "Error." });
      await load();  // back to what the server says
      return false;
    }
  }

  async function toggleNotes(l: LessonT) {
    if (openNotes === l.id) { setOpenNotes(null); return; }
    setOpenNotes(l.id); setNotes(""); setNotesBusy(true);
    try {
      const r = await api<{ notes: string | null }>(`/api/lessons/${l.id}/progress`);
      setNotes(r.notes ?? "");
    } catch { setMsg({ ok: false, text: "No se pudieron leer los apuntes." }); }
    finally { setNotesBusy(false); }
  }

  function setOpenFor(moduleId: string, isOpen: boolean) {
    setOpen((prev) => {
      const n = new Set(prev);
      if (isOpen) n.add(moduleId); else n.delete(moduleId);
      return n;
    });
  }

  if (!c) return <main><Header user={user} /><p className={msg ? "error" : "muted"}>{msg?.text ?? "Cargando…"}</p></main>;
  const lessonName = (lid: string) => lessons.find((l) => l.id === lid)?.title;
  const shownConcepts = allConcepts ? concepts : concepts.slice(0, CONCEPTS_SHOWN);

  return (
    <main>
      <Header user={user} />
      <p className="muted"><Link href="/learning">← Aprendizaje</Link>{c.program ? ` · ${c.program}` : ""}</p>
      <div className="row">
        <h1 style={{ marginBottom: 0 }}>{c.title}</h1>
        <select value={c.status} onChange={(e) => act(() => api(`/api/courses/${c.id}`, { method: "PATCH", body: JSON.stringify({ status: e.target.value }) }))}>
          {Object.entries(STATUS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
      </div>
      <p className="muted">{stats.done}/{stats.total} lecciones · {hours(stats.minutes)} de estudio</p>
      <Bar percent={stats.percent} />
      {stats.next && (
        <p style={{ marginBottom: 0 }}>
          <Link href={`/learning/lessons/${stats.next.id}`}><strong>{stats.done === 0 ? "Empezar el curso" : "Continuar"}</strong></Link>
          <span className="muted"> · {stats.next.title}</span>
        </p>
      )}
      {msg && <p className={msg.ok ? "ok" : "error"}>{msg.text}</p>}

      <div className="row">
        <h2 style={{ marginBottom: 0 }}>Estructura <span className="muted" style={{ fontSize: "0.85rem", fontWeight: 400 }}>({c.modules.length} módulos)</span></h2>
        <span className="row" style={{ gap: 8 }}>
          <button onClick={() => setOpen(new Set(c.modules.map((m) => m.id)))}>Abrir todos</button>
          <button onClick={() => setOpen(new Set())}>Cerrar todos</button>
          <label className="muted" style={{ margin: 0, fontSize: "0.85rem", display: "flex", alignItems: "center", gap: 4 }}>
            <input type="checkbox" style={{ width: "auto" }} checked={editing} onChange={(e) => setEditing(e.target.checked)} />
            Editar estructura
          </label>
        </span>
      </div>

      {editing && (
        <div className="row" style={{ justifyContent: "flex-start", gap: 8, margin: "8px 0" }}>
          <button className={c.modules.length ? "" : "primary"} onClick={() => {
            if (c.modules.length && !confirm("¿Sustituir los módulos y lecciones actuales (y su progreso) por los que salen de los materiales?")) return;
            act(() => api(`/api/courses/${c.id}/structure`, { method: "POST", body: JSON.stringify({ replace: c.modules.length > 0 }) }), "Estructura creada a partir de los capítulos de los materiales.");
          }}>{c.modules.length ? "Rehacer desde los materiales" : "Crear la estructura desde los materiales"}</button>
          <span className="muted" style={{ fontSize: "0.85rem" }}>Módulos y lecciones salen de los capítulos de sus documentos; cada lección tiene su lectura de comprensión.</span>
        </div>
      )}
      {!editing && c.modules.length === 0 && (
        <p className="muted">Sin módulos. Activa «Editar estructura» para crearlos a partir de los materiales o a mano.</p>
      )}

      {c.modules.length > 4 && (
        <nav className="toc" aria-label="Módulos del curso">
          {c.modules.map((m, i) => (
            <button key={m.id} style={{ padding: 0, border: 0, background: "none", color: "var(--accent)", cursor: "pointer" }}
              onClick={() => { setOpenFor(m.id, true); requestAnimationFrame(() => document.getElementById(`m-${m.id}`)?.scrollIntoView({ block: "start" })); }}>
              {i + 1}. {m.title}
            </button>
          ))}
        </nav>
      )}

      {c.modules.map((m) => {
        const isOpen = open.has(m.id);
        const done = m.lessons.filter((l) => l.progress.status === "completed").length;
        const mats = m.lessons.flatMap((l) => l.materials);
        const pending = mats.filter((x) => x.status !== "ready" && x.status !== "failed").length;
        const failed = mats.filter((x) => x.status === "failed").length;
        return (
          <details className="card" key={m.id} id={`m-${m.id}`} open={isOpen} style={{ marginBottom: 8, scrollMarginTop: 12 }}
            onToggle={(e) => setOpenFor(m.id, (e.currentTarget as HTMLDetailsElement).open)}>
            <summary style={{ cursor: "pointer" }}>
              <h3 style={{ display: "inline", margin: 0, fontSize: "1rem" }}>
                {m.title}{" "}
                <span className="muted" style={{ fontWeight: 400, fontSize: "0.85rem" }}>
                  · {m.lessons.length} lección(es)
                  {done > 0 && ` · ${done} completada(s)`}
                  {pending > 0 && ` · ${mats.length - pending}/${mats.length} materiales listos`}
                  {failed > 0 && ` · ${failed} con error`}
                </span>
              </h3>
            </summary>
            {isOpen && (
              <>
                <ModuleQuizzes moduleId={m.id} items={quizzesOf[m.id] ?? []} onChanged={loadQuizzes} />
                {m.lessons.length > 0 && (
                  <table>
                    <thead>
                      <tr>
                        <th style={{ width: 28 }} scope="col"><span title="Completada">✓</span></th>
                        <th scope="col" style={{ textAlign: "left" }}>Lección</th>
                        <th scope="col" style={{ textAlign: "left" }}>Estado</th>
                        <th scope="col"><span className="muted" style={{ fontWeight: 400 }}>Acciones</span></th>
                      </tr>
                    </thead>
                    <tbody>
                      {m.lessons.map((l) => (
                        <tr key={l.id}>
                          <td style={{ width: 28 }}>
                            <input type="checkbox" style={{ width: "auto" }} checked={l.progress.status === "completed"}
                              aria-label={`Completada: ${l.title}`}
                              onChange={(e) => {
                                const status = e.target.checked ? "completed" : "in_progress";
                                progress(l.id, { status }, { status });
                              }} />
                          </td>
                          <td>
                            <Link href={`/learning/lessons/${l.id}`}>{l.title}</Link>
                            {l.progress.understanding != null && <span className="badge" style={{ marginLeft: 6 }} title="Tu mejor explicación">comprensión {l.progress.understanding}</span>}
                            {l.materials.map((x) => (
                              <div key={x.id} className="muted">
                                📄 {x.title}
                                {MAT_STATUS[x.status] && (
                                  <span className={x.status === "failed" ? "error" : "muted"} style={{ fontSize: "0.82rem" }}> — {MAT_STATUS[x.status]}</span>
                                )}
                              </div>
                            ))}
                            {openNotes === l.id && (
                              <form onSubmit={(e) => {
                                e.preventDefault();
                                progress(l.id, { notes }, { has_notes: notes.trim().length > 0 }).then((ok) => {
                                  if (!ok) return;  // progress() already said what went wrong
                                  setMsg({ ok: true, text: "Apuntes guardados." });
                                  setOpenNotes(null);
                                });
                              }}>
                                <textarea rows={4} style={{ width: "100%" }} value={notes} disabled={notesBusy}
                                  placeholder={notesBusy ? "Leyendo…" : ""} onChange={(e) => setNotes(e.target.value)} />
                                <button disabled={notesBusy}>Guardar apuntes</button>
                              </form>
                            )}
                          </td>
                          <td className="muted">{LESSON_STATUS[l.progress.status]} · {hours(l.progress.time_spent_minutes)}</td>
                          <td style={{ whiteSpace: "nowrap" }}>
                            <button onClick={() => progress(l.id, { add_minutes: 30, status: l.progress.status === "not_started" ? "in_progress" : undefined })}>+30 min</button>{" "}
                            <button onClick={() => toggleNotes(l)}>Apuntes{l.progress.has_notes ? " ✓" : ""}</button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
                {editing && (
                  <div className="row" style={{ justifyContent: "flex-start", gap: 8, marginTop: 8 }}>
                    <form className="row" style={{ justifyContent: "flex-start" }} onSubmit={(e) => {
                      e.preventDefault();
                      act(() => api(`/api/modules/${m.id}/lessons`, { method: "POST", body: JSON.stringify({ title: newLesson[m.id] }) })).then(() => setNewLesson({ ...newLesson, [m.id]: "" }));
                    }}>
                      <input style={{ maxWidth: 300 }} placeholder="Nueva lección" value={newLesson[m.id] ?? ""} onChange={(e) => setNewLesson({ ...newLesson, [m.id]: e.target.value })} required />
                      <button>Añadir</button>
                    </form>
                    <button onClick={() => { if (confirm(`¿Borrar «${m.title}» y sus ${m.lessons.length} lección(es), con su progreso?`)) act(() => api(`/api/modules/${m.id}`, { method: "DELETE" }), "Módulo borrado."); }}>Borrar módulo</button>
                  </div>
                )}
              </>
            )}
          </details>
        );
      })}
      {editing && (
        <form className="card row" style={{ justifyContent: "flex-start" }} onSubmit={(e) => {
          e.preventDefault();
          act(() => api(`/api/courses/${c.id}/modules`, { method: "POST", body: JSON.stringify({ title: newModule }) })).then(() => setNewModule(""));
        }}>
          <input style={{ maxWidth: 300 }} placeholder="Nuevo módulo" value={newModule} onChange={(e) => setNewModule(e.target.value)} required />
          <button>Añadir módulo</button>
        </form>
      )}

      <h2>Materiales de todo el curso</h2>
      <div className="card">
        {c.materials.length === 0 && c.modules.every((m) => m.lessons.every((l) => l.materials.length === 0)) && <p className="muted" style={{ marginTop: 0 }}>Sin materiales. Sube los documentos en la Biblioteca y asócialos aquí.</p>}
        {c.materials.map((x) => (
          <div key={x.id}>
            📄 {x.title} <span className="muted">(curso)</span>
            {MAT_STATUS[x.status] && <span className={x.status === "failed" ? "error" : "muted"} style={{ fontSize: "0.82rem" }}> — {MAT_STATUS[x.status]}</span>}
          </div>
        ))}
        {!editing ? (
          <p className="muted" style={{ marginBottom: 0, fontSize: "0.85rem" }}>
            Los materiales de cada lección están dentro de su módulo. Para asociar uno nuevo, activa «Editar estructura».
          </p>
        ) : (
          <form className="row" style={{ justifyContent: "flex-start", marginTop: 8 }} onSubmit={(e) => {
            e.preventDefault();
            act(() => api(`/api/courses/${c.id}/materials`, { method: "POST", body: JSON.stringify({ source_id: mat.source_id, lesson_id: mat.lesson_id || null }) }), "Material asociado.");
          }}>
            <select value={mat.source_id} onChange={(e) => setMat({ ...mat, source_id: e.target.value })} required>
              <option value="">{sources ? "Elige una fuente de la biblioteca…" : "Cargando la biblioteca…"}</option>
              {(sources ?? []).map((s) => <option key={s.id} value={s.id}>{s.title}</option>)}
            </select>
            <select value={mat.lesson_id} onChange={(e) => setMat({ ...mat, lesson_id: e.target.value })}>
              <option value="">Todo el curso</option>
              {c.modules.flatMap((m) => m.lessons.map((l) => <option key={l.id} value={l.id}>{m.title} · {l.title}</option>))}
            </select>
            <button disabled={!sources}>Asociar</button>
          </form>
        )}
      </div>

      <h2>Conceptos de este curso ({concepts.length}) <Link className="badge" href={`/study?course=${c.id}`}>lagunas de este curso</Link></h2>
      <div className="card">
        {concepts.length === 0 ? <p className="muted" style={{ margin: 0 }}>Aparecerán cuando haya afirmaciones que citen los materiales de este curso.</p> : (
          <>
            {shownConcepts.map((k) => (
              <div key={k.id}>
                <Link href={`/concepts/${k.slug}`}>{k.name}</Link> <span className="muted">· {k.claims} afirmación(es){k.lessons.length ? ` · ${k.lessons.map(lessonName).filter(Boolean).join(", ")}` : ""}</span>
              </div>
            ))}
            {concepts.length > CONCEPTS_SHOWN && (
              <p style={{ marginBottom: 0 }}>
                <button onClick={() => setAllConcepts(!allConcepts)}>
                  {allConcepts ? `Ver solo los ${CONCEPTS_SHOWN} primeros` : `Ver los ${concepts.length - CONCEPTS_SHOWN} restantes`}
                </button>
              </p>
            )}
          </>
        )}
      </div>
    </main>
  );
}
