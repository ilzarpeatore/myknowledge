"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { DocReader, FORMAT_NAMES, readableInApp } from "@/components/DocReader";
import { PdfViewer } from "@/components/PdfViewer";
import { api } from "@/lib/api";

type Src = { id: string; title: string; versions: { id: string; mime: string }[] };

/** Reads a library source inside another page (e.g. a study's sheet): a PDF in its
 *  viewer, and Word, PowerPoint, EPUB or text in the document reader. Shows nothing
 *  for audio and video, which have their own player. */
export function SourceReader({ sourceId, height = "75vh", open = true }: { sourceId: string; height?: string; open?: boolean }) {
  const [s, setS] = useState<Src | null>(null);
  useEffect(() => { api<Src>(`/api/sources/${sourceId}`).then(setS).catch(() => {}); }, [sourceId]);
  const v = s?.versions.at(-1);
  if (!s || !v) return null;
  const isPdf = v.mime === "application/pdf";
  if (!isPdf && !readableInApp(v.mime)) return null;
  return (
    <details open={open} style={{ marginBottom: 12 }}>
      <summary>
        <strong>Leer: {s.title}</strong>{" "}
        <span className="muted" style={{ fontSize: "0.85rem" }}>
          {!isPdf && FORMAT_NAMES[v.mime] ? `· ${FORMAT_NAMES[v.mime]} ` : ""}
          · <Link href={`/read/${s.id}?v=${v.id}`}>pantalla completa</Link>
        </span>
      </summary>
      {isPdf ? (
        <PdfViewer url={`/api/sources/${s.id}/versions/${v.id}/file`} docKey={v.id} height={height} annotationsUrl={`/api/sources/${s.id}/versions/${v.id}/annotations`} />
      ) : (
        <DocReader sourceId={s.id} versionId={v.id} mime={v.mime} height={height} />
      )}
    </details>
  );
}
