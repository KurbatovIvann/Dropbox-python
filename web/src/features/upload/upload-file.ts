import { apiJson, putToStorage, type FileItem } from "@/lib/api";

interface UploadTicket {
  file_id: string;
  upload_url: string;
  headers: Record<string, string>;
  expires_at: string;
}

/**
 * The three steps of the golden-slice upload: reserve and presign, PUT the bytes straight to
 * storage, then ask the API to check the object and mark the file ready.
 */
export async function uploadFile(
  file: File,
  { signal, onProgress }: { signal: AbortSignal; onProgress: (fraction: number) => void },
): Promise<FileItem> {
  const ticket = await apiJson<UploadTicket>("/uploads", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name: file.name, size: file.size, content_type: file.type }),
    signal,
  });
  await putToStorage(ticket.upload_url, file, { headers: ticket.headers, onProgress, signal });
  return apiJson<FileItem>(`/uploads/${encodeURIComponent(ticket.file_id)}/complete`, {
    method: "POST",
    signal,
  });
}
