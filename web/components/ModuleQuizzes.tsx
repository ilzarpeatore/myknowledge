"use client";

import Link from "next/link";
import { useState } from "react";
import { api, ApiError } from "@/lib/api";
import type { QuizSummary } from "@/lib/study";

/** Quizzes of a course module: generate one with AI from the module's materials.
 *  The quizzes arrive from the page, which asks for the whole course in one request:
 *  one per module meant 19 of them on a course this size, all to draw a button. */
export function ModuleQuizzes({
  moduleId,
  items,
  onChanged,
}: {
  moduleId: string;
  items: QuizSummary[];
  onChanged: () => void;
}) {
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const generating = busy || items.some((q) => q.status === "generating");

  async function create() {
    setErr(null);
    setBusy(true);
    try {
      await api(`/api/modules/${moduleId}/quizzes`, { method: "POST" });
      onChanged();
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : "Error.");
    } finally {
      setBusy(false);
    }
  }
  const best = (q: QuizSummary) => Math.max(...q.attempts.map((a) => a.score ?? 0), 0);

  return (
    <div style={{ marginTop: 6 }}>
      <div className="row" style={{ justifyContent: "flex-start", gap: 8 }}>
        <button onClick={create} disabled={generating}>{generating ? "Preparando cuestionario…" : "Cuestionario del módulo (IA)"}</button>
        {items.map((q) => (
          <span key={q.id} className="muted" style={{ fontSize: "0.85rem" }}>
            {q.status === "ready" ? <Link href={`/quiz/${q.id}`}>{q.title.split(" · ").at(-1)}</Link> : q.status === "failed" ? <span className="error" title={q.error ?? ""}>falló</span> : "…"}
            {q.attempts.length > 0 && ` (mejor ${Math.round(best(q) * 100)} %)`}
          </span>
        ))}
      </div>
      {err && <p className="error">{err}</p>}
    </div>
  );
}
