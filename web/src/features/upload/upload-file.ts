import { apiFetch, apiJson, putToStorage, type FileItem } from "@/lib/api";

interface UploadTicket {
  file_id: string;
  upload_url: string;
  headers: Record<string, string>;
  expires_at: string;
}

interface UploadOptions {
  /** The folder it goes to; null is the top level. */
  parentId: string | null;
  signal: AbortSignal;
  onProgress: (fraction: number) => void;
}

/**
 * The three steps of an upload: reserve and presign, PUT the bytes straight to storage, then ask
 * the API to check the object and mark the file ready.
 */
export async function uploadFile(
  file: File,
  { parentId, signal, onProgress }: UploadOptions,
): Promise<FileItem> {
  // Not aborted by the signal: without the answer, nobody could give the reservation back.
  const ticket = await apiJson<UploadTicket>("/uploads", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name: file.name,
      size: file.size,
      content_type: file.type,
      ...(parentId && { parent_id: parentId }),
    }),
  });
  const path = `/uploads/${encodeURIComponent(ticket.file_id)}`;
  try {
    await putToStorage(ticket.upload_url, file, { headers: ticket.headers, onProgress, signal });
  } catch (error) {
    // Cancelled or failed: give the reserved bytes back. If this fails too, the server does it a
    // day later, so there is nothing to tell the person.
    void apiFetch(path, { method: "DELETE" }).catch(() => undefined);
    throw error;
  }
  return apiJson<FileItem>(`${path}/complete`, { method: "POST", signal });
}
