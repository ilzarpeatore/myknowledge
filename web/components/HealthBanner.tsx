"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { HEALTH_ADVICE } from "@/lib/health";

type Check = { key: string; label: string; status: "ok" | "warn" | "fail"; detail: string };

/** A warning on the home page when something needs attention, said plainly. */
export function HealthBanner() {
  const [bad, setBad] = useState<Check[]>([]);
  useEffect(() => {
    api<{ checks: Check[] }>("/api/system/health").then((h) => setBad(h.checks.filter((c) => c.status !== "ok"))).catch(() => {});
  }, []);
  if (bad.length === 0) return null;
  const fail = bad.some((c) => c.status === "fail");
  return (
    <div className="card" style={{ borderLeft: `4px solid ${fail ? "#c62828" : "#b26a00"}`, marginBottom: 12 }}>
      <strong>{fail ? "Hay un problema" : "Hay algo que revisar"}</strong>
      <ul style={{ margin: "6px 0" }}>
        {bad.map((c) => <li key={c.key}>{HEALTH_ADVICE[c.key]?.problem ?? `${c.label}: ${c.detail}`}</li>)}
      </ul>
      <Link href="/system">Qué hacer →</Link>
    </div>
  );
}
