/** A storage PUT that did not succeed: `status` is 0 for a network or CORS failure. */
export class StorageUploadError extends Error {
  readonly status: number;

  constructor(status: number) {
    super(status === 0 ? "Network error" : `Storage answered HTTP ${status}`);
    this.name = "StorageUploadError";
    this.status = status;
  }
}

// The browser sets these itself; `Content-Length` comes from the file and must equal the signed size.
const BROWSER_OWNED_HEADERS = new Set(["content-length", "host"]);

export interface PutOptions {
  headers: Record<string, string>;
  /** Called with the fraction sent so far, 0..1. */
  onProgress?: (fraction: number) => void;
  /** Aborting it stops the transfer; the promise then rejects like a network failure. */
  signal?: AbortSignal;
}

/**
 * PUT the bytes straight to a presigned storage URL (ADR-004: bytes never pass through the API).
 * XMLHttpRequest, not fetch, because only XHR reports upload progress. No bearer token is sent.
 */
export function putToStorage(url: string, body: Blob, options: PutOptions): Promise<void> {
  return new Promise((resolve, reject) => {
    options.signal?.throwIfAborted();
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", url);
    for (const [name, value] of Object.entries(options.headers)) {
      if (!BROWSER_OWNED_HEADERS.has(name.toLowerCase())) xhr.setRequestHeader(name, value);
    }
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0)
        options.onProgress?.(Math.round(event.loaded / event.total));
    };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        options.onProgress?.(1);
        resolve();
      } else {
        reject(new StorageUploadError(xhr.status));
      }
    };
    xhr.onerror = () => {
      reject(new StorageUploadError(0));
    };
    xhr.onabort = () => {
      reject(new StorageUploadError(0));
    };
    options.signal?.addEventListener("abort", () => {
      xhr.abort();
    });
    xhr.send(body);
  });
}
