"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Header } from "@/components/Header";
import { HealthBanner } from "@/components/HealthBanner";
import { Bar, type Course } from "@/lib/learning";
import { api, ApiError } from "@/lib/api";
import { jobKind } from "@/lib/health";

type Status = { jobs: Record<string, number> };
type Overview = {
  counts: { programs: number; courses: number; sources: number; concepts: number; open_reviews: number };
  in_progress: Course[];
};
type Job = { id: string; kind: string; status: string; progress: number; last_error: string | null; created_at: string };
type StudySummary = { due_now: number; reviewed_today: number; streak?: number };
type Recent = { id: string; title: string; status: string; created_at: string; concepts?: number | null };
const SRC_STATUS: Record<string, string> = { uploaded: "en cola", processing: "procesándose", ready: "lista", failed: "con error" };

/** Where to pick up: what to study today, what waits for you, what arrived last, and
 *  only a short line about background work (the details are in Sistema). */
export default function Home() {
  const router = useRouter();
  const [user, setUser] = useState<string | null>(null);
  const [status, setStatus] = useState<Status | null>(null);
  const [running, setRunning] = useState<Job[]>([]);
  const [ov, setOv] = useState<Overview | null>(null);
  const [study, setStudy] = useState<StudySummary | null>(null);
  const [recent, setRecent] = useState<Recent[]>([]);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [me, st, o] = await Promise.all([
        api<{ username: string }>("/api/auth/me"), api<Status>("/api/status"), api<Overview>("/api/learning/overview"),
      ]);
      setUser(me.username); setStatus(st); setOv(o); setError(null);
      api<StudySummary>("/api/study/summary").then(setStudy).catch(() => {});
      api<{ items: Recent[] }>("/api/sources?limit=5").then((r) => setRecent(r.items)).catch(() => {});
      if ((st.jobs.pending ?? 0) + (st.jobs.processing ?? 0) > 0)
        api<Job[]>("/api/jobs?limit=20").then((js) => setRunning(js.filter((j) => j.status === "processing" || j.status === "pending"))).catch(() => {});
      else setRunning([]);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) router.replace("/login");
      else setError("No se pudo cargar el inicio.");
    }
  }, [router]);

  useEffect(() => {
    load();
    const t = setInterval(load, 10000);
    return () => clearInterval(t);
  }, [load]);

  const failed = status?.jobs.failed ?? 0;
  return (
    <main>
      <Header user={user} />
      {user && <HealthBanner />}
      <h1>Inicio</h1>
      {error && <p className="error">{error}</p>}

      {ov && (
        <div className="grid">
          {([["Fuentes", ov.counts.sources, "/library"], ["Conceptos", ov.counts.concepts, "/concepts"],
             ["Por revisar", ov.counts.open_reviews, "/review"], ["Tarjetas para hoy", study?.due_now ?? "—", "/study"]] as const).map(([label, n, href]) => (
            <Link key={label} href={href} className="card stat" style={{ textDecoration: "none", color: "inherit" }}>
              <strong>{n}</strong><span className="muted">{label}</span>
            </Link>
          ))}
        </div>
      )}

      <h2>Continuar</h2>
      <div className="card">
        <ul className="plain-list">
          {study && study.due_now > 0 && <li><Link href="/study">Repasar {study.due_now} tarjeta(s)</Link>{study.streak ? <span className="muted"> · racha de {study.streak} día(s)</span> : null}</li>}
          {ov && ov.counts.open_reviews > 0 && <li><Link href="/review">Revisar {ov.counts.open_reviews} propuesta(s) pendientes</Link></li>}
          {ov?.in_progress.map((c) => (
            <li key={c.id}>
              <Link href={c.progress.next_lesson ? `/learning/lessons/${c.progress.next_lesson.id}` : `/learning/courses/${c.id}`}>Seguir con «{c.title}»{c.progress.next_lesson ? `: ${c.progress.next_lesson.title}` : ""}</Link> <span className="muted">{c.progress.completed}/{c.progress.lessons} lecciones</span>
              <Bar percent={c.progress.percent} />
            </li>
          ))}
          {study && study.due_now === 0 && ov && ov.counts.open_reviews === 0 && ov.in_progress.length === 0 && (
            <li className="muted">Nada pendiente. Añade contenido en la <Link href="/library">Biblioteca</Link> o pregunta algo en <Link href="/ask">Preguntar</Link>.</li>
          )}
        </ul>
      </div>

      <h2>Últimas fuentes</h2>
      <div className="card">
        {recent.length === 0 ? <p className="muted" style={{ margin: 0 }}>La biblioteca está vacía. <Link href="/library">Añade tu primer documento</Link>.</p> : (
          <ul className="plain-list">
            {recent.map((s) => (
              <li key={s.id}>
                <Link href={`/sources/${s.id}`}>{s.title}</Link>{" "}
                <span className="muted">· {SRC_STATUS[s.status] ?? s.status}{s.concepts ? ` · ${s.concepts} concepto(s)` : ""} · {new Date(s.created_at).toLocaleDateString("es-ES")}</span>
              </li>
            ))}
          </ul>
        )}
      </div>

      {(running.length > 0 || failed > 0) && (
        <p className="muted" style={{ marginTop: 12 }}>
          {running.length > 0 && <>Trabajando: {running.slice(0, 3).map((j) => `${jobKind(j.kind)}${j.status === "processing" ? ` (${Math.round(j.progress * 100)} %)` : ""}`).join(" · ")}{running.length > 3 ? ` y ${running.length - 3} más` : ""}. </>}
          {failed > 0 && <><Link href="/system">{failed} trabajo(s) con error</Link>.</>}
        </p>
      )}
    </main>
  );
}
