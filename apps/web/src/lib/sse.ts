export type SSEvent = { event: string; data: string };
/** Frames are retained across network chunks; CRLF and multi-line data are supported. */
export class SSEParser {
  private buffer = "";
  feed(text: string): SSEvent[] {
    this.buffer += text;
    const events: SSEvent[] = [];
    let match: RegExpExecArray | null;
    while ((match = /\r?\n\r?\n/.exec(this.buffer))) {
      const frame = this.buffer.slice(0, match.index);
      this.buffer = this.buffer.slice(match.index + match[0].length);
      let event = "message";
      const data: string[] = [];
      for (const line of frame.split(/\r?\n/)) {
        if (line.startsWith(":")) continue;
        const colon = line.indexOf(":");
        const field = colon < 0 ? line : line.slice(0, colon);
        const value = colon < 0 ? "" : line.slice(colon + 1).replace(/^ /, "");
        if (field === "event") event = value;
        if (field === "data") data.push(value);
      }
      if (data.length) events.push({ event, data: data.join("\n") });
    }
    return events;
  }
}
export async function readSSE(body: ReadableStream<Uint8Array>, consume: (event: SSEvent) => void, signal?: AbortSignal) {
  const reader = body.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true });
  const parser = new SSEParser();
  let terminal = false;
  try {
    while (true) {
      signal?.throwIfAborted();
      const { value, done } = await reader.read();
      const text = done ? decoder.decode() : decoder.decode(value, { stream: true });
      for (const event of parser.feed(text)) {
        consume(event);
        if (["done", "no_answer", "error"].includes(event.event)) { terminal = true; break; }
      }
      if (terminal || done) break;
    }
    if (!terminal) throw new Error("Поток прерван до завершения ответа. Полученная часть сохранена на экране.");
  } finally { await reader.cancel().catch(() => undefined); reader.releaseLock(); }
}
