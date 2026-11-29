"use client";

import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { Header } from "@/components/Header";
import { api, ApiError } from "@/lib/api";
import { money } from "@/lib/chapters";
import { clock } from "@/lib/knowledge";
import { useMe } from "@/lib/useMe";

type Version = { id: string; mime: string; original_filename: string | null };
type Source = { id: string; title: string; kind: string; url: string | null; versions: Version[] };

function youtubeId(url: string | null) {
  const m = url?.match(/^https:\/\/www\.youtube\.com\/watch\?v=([A-Za-z0-9_-]{11})$/);
  return m ? m[1] : null;
}
type Line = {
  t_ms: number; text: string; segment_id: string;
  /** Who speaks, when the voices were told apart (see «Quién habla» in the source). */
  speaker: string | null; speaker_name: string | null;
};
/** How much of this version is translated, and what the rest would cost. */
type Translation = {
  language: string; segments: number; translated: number; running: string | null;
  estimate: { segments: number; lines: number; cost_usd: number | null };
};

/** Plays an audio/video source from the cited second, with its timed transcript. */
function Player() {
  const user = useMe();
  const { id } = useParams<{ id: string }>();
  const params = useSearchParams();
  const startMs = Number(params.get("t") ?? 0);
  const [src, setSrc] = useState<Source | null>(null);
  const [lines, setLines] = useState<Line[]>([]);
  const [now, setNow] = useState(startMs);
  const [ytStart, setYtStart] = useState({ ms: startMs, auto: false });
  // The transcript is the language of the audio; a translation is read beside it.
  const [spanish, setSpanish] = useState(false);
  const [tr, setTr] = useState<Translation | null>(null);
  const [trMsg, setTrMsg] = useState<string | null>(null);
  const media = useRef<HTMLVideoElement & HTMLAudioElement>(null);
  const active = useRef<HTMLDivElement>(null);

  const version = src?.versions.find((v) => v.id === params.get("v")) ?? src?.versions.at(-1);
  const translatedCount = tr?.translated ?? 0;
  useEffect(() => { if (user) api<Source>(`/api/sources/${id}`).then(setSrc); }, [user, id]);
  useEffect(() => {
    if (!version) return;
    const q = spanish ? "?language=es" : "";
    api<Line[]>(`/api/sources/${id}/versions/${version.id}/transcript${q}`).then(setLines);
    // `translated` grows while a translation runs: the lines are fetched again with it
  }, [id, version, spanish, translatedCount]);
  const loadTr = useCallback(() => {
    if (!version) return;
    api<Translation>(`/api/sources/${id}/versions/${version.id}/translation?language=es`)
      .then(setTr).catch(() => {});
  }, [id, version]);
  useEffect(() => { if (version) loadTr(); }, [version, loadTr]);
  useEffect(() => {
    if (!tr?.running) return;
    const t = setInterval(loadTr, 5000);
    return () => clearInterval(t);
  }, [tr?.running, loadTr]);
  useEffect(() => { active.current?.scrollIntoView({ block: "center" }); }, [lines.length]);

  if (!src || !version) return <main><Header user={user} /><p className="muted">Cargando…</p></main>;
  const fileUrl = `/api/sources/${id}/versions/${version.id}/file`;
  const yt = youtubeId(src.url);
  const isMedia = !!yt || version.mime.startsWith("audio/") || version.mime.startsWith("video/");
  const current = lines.reduce((acc, l, i) => (l.t_ms <= now ? i : acc), -1);
  const seek = (ms: number) => {
    if (yt) { setYtStart({ ms, auto: true }); setNow(ms); return; }
    if (media.current) { media.current.currentTime = ms / 1000; media.current.play().catch(() => {}); }
    setNow(ms);
  };
  const common = {
    ref: media, controls: true, preload: "metadata" as const, src: fileUrl,
    onLoadedMetadata: () => { if (media.current && startMs) media.current.currentTime = startMs / 1000; },
    onTimeUpdate: () => media.current && setNow(media.current.currentTime * 1000),
    style: { width: "100%", maxHeight: "45vh", background: "#000" },
  };

  return (
    <main>
      <Header user={user} />
      <p className="muted"><Link href="/library">← Biblioteca</Link></p>
      <h1 style={{ marginBottom: 8 }}>{src.title}</h1>
      {yt ? (
        <div style={{ position: "relative", paddingTop: "56.25%" }}>
          <iframe
            key={`${ytStart.ms}-${ytStart.auto}`}
            src={`https://www.youtube-nocookie.com/embed/${yt}?start=${Math.floor(ytStart.ms / 1000)}${ytStart.auto ? "&autoplay=1" : ""}`}
            title={src.title} allow="autoplay; encrypted-media; picture-in-picture" allowFullScreen
            referrerPolicy="strict-origin-when-cross-origin"
            style={{ position: "absolute", inset: 0, width: "100%", height: "100%", border: 0 }} />
        </div>
      ) : isMedia ? (
        version.mime.startsWith("video/") ? <video {...common} /> : <audio {...common} />
      ) : (
        <p className="muted">Solo hay subtítulos de esta fuente (sin audio ni vídeo).</p>
      )}
      {startMs > 0 && <p className="muted">Cita en {clock(startMs)}.</p>}
      {yt && <p className="muted"><a href={`${src.url}&t=${Math.floor(now / 1000)}s`} target="_blank" rel="noopener noreferrer">Abrir en YouTube</a></p>}
      <div className="row" style={{ alignItems: "baseline" }}>
        <h2 style={{ marginBottom: 0 }}>Transcripción</h2>
        {tr && tr.segments > 0 && (
          <span className="row" style={{ gap: 8 }}>
            {tr.translated > 0 && (
              <label className="muted" style={{ margin: 0, fontSize: "0.85rem", display: "flex", alignItems: "center", gap: 4 }}>
                <input type="checkbox" style={{ width: "auto" }} checked={spanish}
                  onChange={(e) => setSpanish(e.target.checked)} />
                En español{tr.translated < tr.segments ? ` (${tr.translated}/${tr.segments})` : ""}
              </label>
            )}
            {tr.running ? (
              <span className="muted" style={{ fontSize: "0.85rem" }}>Traduciendo…</span>
            ) : tr.estimate.segments > 0 && (
              <button onClick={async () => {
                setTrMsg(null);
                try {
                  await api(`/api/sources/${id}/versions/${version.id}/translation`,
                    { method: "POST", body: JSON.stringify({ language: "es" }) });
                  setTrMsg("Traduciendo en segundo plano; aparecerá aquí al terminar.");
                  loadTr();
                } catch (e) { setTrMsg(e instanceof ApiError ? e.message : "Error."); }
              }}>
                {tr.translated > 0 ? "Traducir lo que falta" : "Traducir al español"}
                {tr.estimate.cost_usd != null ? ` (${money(tr.estimate.cost_usd)})` : ""}
              </button>
            )}
          </span>
        )}
      </div>
      {trMsg && <p className="muted" style={{ fontSize: "0.85rem" }}>{trMsg}</p>}
      {spanish && (
        <p className="muted" style={{ fontSize: "0.85rem", marginTop: 0 }}>
          Traducción para leer. Las citas siguen apuntando al original: son las palabras
          exactas del ponente.
        </p>
      )}
      {lines.some((l) => l.speaker) ? (
        <p className="muted" style={{ marginTop: 0, fontSize: "0.85rem" }}>
          Cada línea dice quién habla. Los nombres se ponen en «Quién habla», en la{" "}
          <Link href={`/sources/${src.id}`}>ficha de la fuente</Link>.
        </p>
      ) : lines.length > 0 ? (
        <p className="muted" style={{ marginTop: 0, fontSize: "0.85rem" }}>
          Si hay varias voces, en la <Link href={`/sources/${src.id}`}>ficha de la fuente</Link> puedes
          distinguir quién habla.
        </p>
      ) : null}
      <div className="card" style={{ maxHeight: "50vh", overflowY: "auto" }}>
        {lines.length === 0 && <p className="muted">Sin transcripción todavía.</p>}
        {lines.map((l, i) => {
          const sameVoice = i > 0 && lines[i - 1].speaker === l.speaker;
          return (
            <div key={i} ref={l.t_ms <= startMs && (lines[i + 1]?.t_ms ?? Infinity) > startMs ? active : undefined}
              style={{ display: "flex", gap: 10, padding: "2px 4px", background: i === current ? "var(--highlight, #fff3b0)" : undefined }}>
              <button onClick={() => seek(l.t_ms)} disabled={!isMedia} style={{ minWidth: 70 }} aria-label={`Ir a ${clock(l.t_ms)}`}>
                {clock(l.t_ms)}
              </button>
              <span>
                {l.speaker && !sameVoice && (
                  <strong style={{ marginRight: 6 }}>{l.speaker_name ?? l.speaker}:</strong>
                )}
                {l.text}
              </span>
            </div>
          );
        })}
      </div>
    </main>
  );
}

export default function PlayPage() {
  return <Suspense><Player /></Suspense>;
}
