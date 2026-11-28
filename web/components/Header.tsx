"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";

/** The pages that are always visible, and the rest grouped into menus so the bar
 *  never takes two lines. On a phone everything lives behind the ☰ button. */
const MAIN = [
  { href: "/", label: "Inicio" },
  { href: "/learning", label: "Aprendizaje" },
  { href: "/study", label: "Estudiar" },
  { href: "/library", label: "Biblioteca" },
  { href: "/search", label: "Buscar" },
  { href: "/ask", label: "Preguntar" },
];
const GROUPS: { label: string; links: { href: string; label: string }[] }[] = [
  {
    label: "Conocimiento",
    links: [
      { href: "/concepts", label: "Conceptos" },
      { href: "/tree", label: "Árbol" },
      { href: "/graph", label: "Grafo" },
      { href: "/analysis", label: "Análisis" },
      { href: "/review", label: "Revisión" },
    ],
  },
  {
    label: "Fuentes",
    links: [
      { href: "/studies", label: "Estudios" },
      { href: "/references", label: "Referencias" },
      { href: "/people", label: "Autores" },
      { href: "/highlights", label: "Subrayados" },
      { href: "/imports", label: "Importar" },
    ],
  },
  {
    label: "Ajustes",
    links: [
      { href: "/ai", label: "IA" },
      { href: "/system", label: "Sistema" },
    ],
  },
];

const ALL = [...MAIN, ...GROUPS.flatMap((g) => g.links)];

function isActive(path: string, href: string) {
  return path === href || (href !== "/" && path.startsWith(href));
}

export function Header({ user }: { user: string | null }) {
  const router = useRouter();
  const path = usePathname();
  // On a phone the whole bar lives behind ☰ (`menu`); a group opens on top of it, so
  // opening one must not close the menu underneath.
  const [menu, setMenu] = useState(false);
  const [group, setGroup] = useState<string | null>(null);
  const bar = useRef<HTMLElement>(null);

  const closeAll = () => { setMenu(false); setGroup(null); };
  // a click outside, or Escape, closes whatever is open
  useEffect(() => {
    if (!menu && !group) return;
    const away = (e: MouseEvent) => {
      if (bar.current && !bar.current.contains(e.target as Node)) closeAll();
    };
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") closeAll(); };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", key);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", key); };
  }, [menu, group]);
  // changing page closes the menu
  useEffect(() => { setMenu(false); setGroup(null); }, [path]);

  async function logout() {
    await api("/api/auth/logout", { method: "POST" }).catch(() => undefined);
    router.replace("/login");
  }

  return (
    <header className="header" ref={bar}>
      <div className="header-bar">
        <strong className="header-brand">
          <Link href="/">Knowledge OS</Link>
        </strong>
        <button
          type="button"
          className="header-toggle"
          aria-expanded={menu}
          aria-label="Menú"
          onClick={() => { setMenu(!menu); setGroup(null); }}
        >
          ☰
        </button>
        <nav className={`header-nav${menu ? " open" : ""}`} aria-label="Secciones">
          {MAIN.map((l) => (
            <Link key={l.href} href={l.href} className={isActive(path, l.href) ? "active" : ""}>
              {l.label}
            </Link>
          ))}
          {GROUPS.map((g) => {
            const here = g.links.some((l) => isActive(path, l.href));
            return (
              <span className="header-group" key={g.label}>
                <button
                  type="button"
                  className={`header-group-button${here ? " active" : ""}`}
                  aria-expanded={group === g.label}
                  onClick={() => setGroup(group === g.label ? null : g.label)}
                >
                  {g.label} <span aria-hidden="true">▾</span>
                </button>
                <span className={`header-menu${group === g.label ? " open" : ""}`}>
                  {g.links.map((l) => (
                    <Link
                      key={l.href}
                      href={l.href}
                      className={isActive(path, l.href) ? "active" : ""}
                    >
                      {l.label}
                    </Link>
                  ))}
                </span>
              </span>
            );
          })}
        </nav>
        {user && (
          <span className="muted header-user">
            <span className="header-username">{user}</span>{" "}
            <button onClick={logout}>Salir</button>
          </span>
        )}
      </div>
    </header>
  );
}

export const HEADER_LINKS = ALL;
