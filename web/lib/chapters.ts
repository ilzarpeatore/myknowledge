export type Level = "essential" | "study" | "detailed";
export type Progress = "reading" | "read" | "studied";

export const PROGRESS: { key: Progress; name: string }[] = [
  { key: "reading", name: "Leyendo" }, { key: "read", name: "Leído" }, { key: "studied", name: "Estudiado" },
];

export const LEVELS: { key: Level; name: string; tip: string }[] = [
  { key: "essential", name: "Esencial", tip: "Las 5-10 ideas clave: repasar en un minuto." },
  { key: "study", name: "Estudio", tip: "Organizado por los apartados del capítulo, con definiciones y datos: estudiar sin releer." },
  { key: "detailed", name: "Detallado", tip: "Punto por punto, cerca del texto: sustituye la lectura." },
];

/** A chapter covers pages (a document) or a stretch of time (a recorded class):
 *  one of the two is filled, and `span` is how it reads either way. */
export type Chapter = {
  id: string; parent_id: string | null; position: number; level: number; title: string;
  page_start: number | null; page_end: number | null; pages: number | null;
  t_start_ms: number | null; t_end_ms: number | null; span: string; is_content: boolean;
  origin: "bookmarks" | "index" | "headings" | "timeline" | "manual"; edited: boolean;
};

export type Listing = {
  version_id: string | null; mime?: string; page_count?: number | null;
  detecting: boolean; can_detect: boolean; timed?: boolean; duration_ms?: number | null;
  items: (Chapter & { summaries: Level[]; progress: Progress | null })[];
};

export type Cite = { fragment_id: string; page: number | null; t_ms?: number | null; quote: string };
export type SummaryContent = {
  overview: string;
  sections: { heading: string; points: { text: string; citations: Cite[] }[] }[];
  key_terms: { term: string; definition: string; citations: Cite[] }[];
};
export type Summary = {
  id: string; level: Level; content: SummaryContent; markdown: string; words: number;
  citations: number; uncited_points: number; origin: string; created_at: string;
};
export type Estimate = { level: Level; tokens: number; target_words: number; model: string | null; usd: number | null; too_long: boolean; by_parts: boolean };

export type ChapterDetail = Chapter & {
  source: { id: string; title: string };
  version: { id: string; mime: string };
  points: Chapter[]; prev: Chapter | null; next: Chapter | null;
  current: Partial<Record<Level, Summary>>;
  history: { id: string; level: Level; words: number; created_at: string }[];
  estimates: Record<Level, Estimate>;
  generating: Partial<Record<Level, string>>;
  failed: Partial<Record<Level, string>>;
  progress: Progress | null;
  concepts: { id: string; slug: string; name: string; claims: number }[];
};

/** mm:ss (or h:mm:ss), and back, for editing a chapter of a recording by hand. */
export function clock(ms: number) {
  const s = Math.max(0, Math.round(ms / 1000));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  const two = (n: number) => String(n).padStart(2, "0");
  return h ? `${h}:${two(m)}:${two(sec)}` : `${m}:${two(sec)}`;
}

export function parseClock(text: string): number | null {
  const parts = text.trim().split(":").map((x) => x.trim());
  if (!parts.length || parts.length > 3 || parts.some((x) => !/^\d+$/.test(x))) return null;
  const n = parts.map(Number);
  const secs = n.length === 3 ? n[0] * 3600 + n[1] * 60 + n[2] : n.length === 2 ? n[0] * 60 + n[1] : n[0];
  return secs * 1000;
}

export const ORIGIN: Record<Chapter["origin"], string> = {
  bookmarks: "marcadores del PDF", index: "índice del libro", headings: "títulos del texto",
  timeline: "transcripción de la clase", manual: "a mano",
};

export function money(usd: number | null) {
  if (usd == null) return "";
  if (usd < 0.01) return "menos de 0,01 $";
  return `≈ ${usd.toFixed(2).replace(".", ",")} $`;
}
