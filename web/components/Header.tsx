"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";

type Item = { href: string; label: string };
type Group = { label: string; items: Item[] };

// The menu, grouped so it fits on one line: what you keep (Biblioteca), what is
// learned from it (Conocimiento), studying it (Aprender), then direct entries.
// On a phone the whole thing lives behind the ☰ button.
const MENU: (Item | Group)[] = [
  { href: "/", label: "Inicio" },
  { label: "Biblioteca", items: [
    { href: "/library", label: "Fuentes" }, { href: "/highlights", label: "Subrayados" },
    { href: "/studies", label: "Estudios" }, { href: "/references", label: "Referencias" },
    { href: "/people", label: "Autores" }, { href: "/imports", label: "Importar" },
  ] },
  { label: "Conocimiento", items: [
    { href: "/concepts", label: "Conceptos" }, { href: "/concepts/families", label: "Familias" },
    { href: "/tree", label: "Árbol" }, { href: "/graph", label: "Grafo" }, { href: "/analysis", label: "Análisis" },
  ] },
  { label: "Aprender", items: [
    { href: "/learning", label: "Cursos y lecciones" }, { href: "/study", label: "Estudiar (tarjetas)" },
  ] },
  { href: "/search", label: "Buscar" },
  { href: "/ask", label: "Preguntar" },
  { href: "/review", label: "Revisión" },
  { label: "Ajustes", items: [{ href: "/ai", label: "IA y conexión con Claude" }, { href: "/system", label: "Sistema" }] },
];

const isActive = (path: string, href: string) =>
  href === "/" ? path === "/" : path === href || path.startsWith(href + "/");

/** How many items wait in Revisión, refreshed at most once a minute per tab. */
function useReviewCount(user: string | null) {
  const [n, setN] = useState<number | null>(null);
  useEffect(() => {
    if (!user) return;
    try {
      const c = JSON.parse(sessionStorage.getItem("kos.reviewCount") ?? "null");
      if (c && Date.now() - c.t < 60_000) { setN(c.n); return; }
    } catch {}
    api<{ open: number }>("/api/review-tasks/count").then((r) => {
      setN(r.open);
      try { sessionStorage.setItem("kos.reviewCount", JSON.stringify({ n: r.open, t: Date.now() })); } catch {}
    }).catch(() => {});
  }, [user]);
  return n;
}

function Menu({ g, path, onPick }: { g: Group; path: string; onPick: () => void }) {
  const ref = useRef<HTMLDetailsElement>(null);
  const active = g.items.some((i) => isActive(path, i.href));
  useEffect(() => {  // close when clicking elsewhere
    const close = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) ref.current.open = false; };
    document.addEventListener("click", close);
    return () => document.removeEventListener("click", close);
  }, []);
  return (
    <details ref={ref} className="menu">
      <summary className={active ? "active" : ""}>{g.label} ▾</summary>
      <div className="menu-items" onClick={() => { if (ref.current) ref.current.open = false; onPick(); }}>
        {g.items.map((i) => (
          <Link key={i.href} href={i.href} className={isActive(path, i.href) ? "active" : ""}>{i.label}</Link>
        ))}
      </div>
    </details>
  );
}

export function Header({ user }: { user: string | null }) {
  const router = useRouter();
  const path = usePathname();
  const pending = useReviewCount(user);
  // Small screens: the bar is the brand plus ☰; the nav opens underneath.
  const [open, setOpen] = useState(false);
  useEffect(() => setOpen(false), [path]);
  async function logout() {
    await api("/api/auth/logout", { method: "POST" }).catch(() => undefined);
    router.replace("/login");
  }
  return (
    <header className="row header">
      <strong className="header-brand"><Link href="/">Knowledge OS</Link></strong>
      <button
        type="button"
        className="header-toggle"
        aria-expanded={open}
        aria-label="Menú"
        onClick={() => setOpen(!open)}
      >
        ☰
      </button>
      <nav className={`row header-nav${open ? " open" : ""}`}>
        {MENU.map((m) => "items" in m ? <Menu key={m.label} g={m} path={path} onPick={() => setOpen(false)} /> : (
          <Link key={m.href} href={m.href} className={isActive(path, m.href) ? "active" : ""} onClick={() => setOpen(false)}>
            {m.label}{m.href === "/review" && pending ? <span className="count">{pending}</span> : null}
          </Link>
        ))}
      </nav>
      {user && (
        <span className="muted header-user">
          <span className="header-username">{user} · </span>
          <button className="link" onClick={logout}>Salir</button>
        </span>
      )}
    </header>
  );
}
