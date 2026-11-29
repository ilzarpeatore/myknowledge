export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    credentials: "same-origin",
    // FormData bodies set their own multipart content-type.
    headers: {
      ...(typeof init?.body === "string" ? { "content-type": "application/json" } : {}),
      ...(init?.headers ?? {}),
    },
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      detail = (await res.json()).detail ?? detail;
    } catch {}
    throw new ApiError(res.status, detail);
  }
  return (res.status === 204 ? undefined : await res.json()) as T;
}

/** The message of the ApiError an aborted upload rejects with. */
export const CANCELLED = "subida cancelada";

export type UploadProgress = { loaded: number; total: number };

export type UploadOptions = {
  onProgress?: (p: UploadProgress) => void;
  signal?: AbortSignal;
};

/** POST a body with upload progress. `fetch` cannot report how much of a request
 *  has gone out, so a 2 GB upload through `api` looks frozen for its whole hour;
 *  XMLHttpRequest reports it, and can be aborted. Same errors as `api`. */
export function upload<T>(path: string, body: FormData, opts: UploadOptions = {}): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", path, true);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) opts.onProgress?.({ loaded: e.loaded, total: e.total });
    };
    xhr.onload = () => {
      let parsed: unknown;
      try {
        parsed = xhr.responseText ? JSON.parse(xhr.responseText) : undefined;
      } catch {}
      if (xhr.status >= 200 && xhr.status < 300) return resolve(parsed as T);
      const detail = (parsed as { detail?: string } | undefined)?.detail;
      reject(new ApiError(xhr.status, detail ?? xhr.statusText ?? "error"));
    };
    // status 0: the browser gives no reason for a failed upload, on purpose.
    xhr.onerror = () => reject(new ApiError(0, "se cortó la conexión al subir"));
    xhr.ontimeout = () => reject(new ApiError(0, "se agotó el tiempo de subida"));
    xhr.onabort = () => reject(new ApiError(0, CANCELLED));
    if (opts.signal) {
      if (opts.signal.aborted) return reject(new ApiError(0, CANCELLED));
      opts.signal.addEventListener("abort", () => xhr.abort(), { once: true });
    }
    xhr.send(body);
  });
}
