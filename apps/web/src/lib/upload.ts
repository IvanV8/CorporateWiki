import { api, post } from "./api";
import { ticketSchema } from "./schemas";

export async function uploadFile(file: File, progress: (value: number) => void, signal: AbortSignal) {
  const mimeTypes: Record<string, string> = {
    md: "text/markdown",
    txt: "text/plain",
    pdf: "application/pdf",
    docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    pptx: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    xlsx: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    html: "text/html",
  };
  const mime = file.type || mimeTypes[file.name.split(".").pop()?.toLowerCase() || ""] || "application/octet-stream";
  const ticket = await api("/v1/uploads", ticketSchema, { ...post({ file_name: file.name, mime, size_bytes: file.size }), signal });
  if (file.size > ticket.max_size) throw new Error("Файл превышает разрешённый сервером размер.");
  await new Promise<void>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const abort = () => xhr.abort();
    if (signal.aborted) { reject(signal.reason); return; }
    signal.addEventListener("abort", abort, { once: true });
    xhr.open(ticket.method, ticket.presigned_url);
    xhr.timeout = 120000;
    // Presigned S3 transfer is the protocol's only request outside the gateway.
    // Never attach gateway cookies to the object store.
    Object.entries(ticket.headers || {}).forEach(([key, value]) => xhr.setRequestHeader(key, value));
    xhr.upload.onprogress = event => { if (event.lengthComputable) progress(Math.round(event.loaded / event.total * 100)); };
    xhr.onload = () => xhr.status >= 200 && xhr.status < 300 ? resolve() : reject(new Error(xhr.status === 413 ? "Файл слишком большой." : `Хранилище отклонило загрузку (${xhr.status}). Получите новую ссылку и повторите.`));
    xhr.onerror = () => reject(new Error("Не удалось передать файл в хранилище."));
    xhr.ontimeout = () => reject(new Error("Время загрузки файла истекло."));
    xhr.onabort = () => reject(new Error("Загрузка отменена."));
    xhr.onloadend = () => signal.removeEventListener("abort", abort);
    xhr.send(file);
  });
  return ticket.upload_id;
}
