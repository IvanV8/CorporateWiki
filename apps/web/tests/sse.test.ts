import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
// Node 23 strips these type-only declarations without a build step.
import { SSEParser, readSSE } from "../src/lib/sse.ts";

const fixture = readFileSync(new URL("../../../contracts/examples/chat-sse-stream.txt", import.meta.url), "utf8").split("# ---------------------------------------------------------------------------")[0];
test("contract fixture parses at every possible character boundary", () => {
  const expected = new SSEParser().feed(fixture);
  assert.equal(expected[0].event, "meta");
  assert.equal(expected.at(-1)?.event, "done");
  assert.equal(expected.filter(e => e.event === "citation").length, 1);
  for (let split = 0; split < fixture.length; split++) {
    const parser = new SSEParser();
    assert.deepEqual([...parser.feed(fixture.slice(0, split)), ...parser.feed(fixture.slice(split))], expected);
  }
});
test("CRLF can split between chunks; comments and multiple data lines", () => {
  const parser = new SSEParser();
  const events = [];
  for (const char of ': ping\r\n\r\nevent: delta\r\ndata: {\r\ndata: "text":"Да"}\r\n\r\n') events.push(...parser.feed(char));
  assert.deepEqual(events, [{ event: "delta", data: '{\n"text":"Да"}' }]);
});
test("UTF-8 multibyte characters survive byte-by-byte delivery", async () => {
  const bytes = new TextEncoder().encode('event: delta\ndata: {"text":"Отпуск"}\n\nevent: done\ndata: {}\n\n');
  const stream = new ReadableStream<Uint8Array>({ start(controller) { for (const byte of bytes) controller.enqueue(new Uint8Array([byte])); controller.close(); } });
  const events: { event: string; data: string }[] = [];
  await readSSE(stream, e => events.push(e));
  assert.equal(JSON.parse(events[0].data).text, "Отпуск");
});
test("truncated stream is an error, never a successful empty answer", async () => {
  const stream = new ReadableStream<Uint8Array>({ start(c) { c.enqueue(new TextEncoder().encode('event: delta\ndata: {"text":"часть"}\n\n')); c.close(); } });
  await assert.rejects(readSSE(stream, () => undefined), /Поток прерван/);
});
test("no_answer is terminal without requiring done", async () => {
  const stream = new ReadableStream<Uint8Array>({ start(c) { c.enqueue(new TextEncoder().encode('event: no_answer\ndata: {"reason":"no_relevant_context"}\n\n')); c.close(); } });
  let event = ""; await readSSE(stream, e => { event = e.event; }); assert.equal(event, "no_answer");
});
test("partial frame is retained until its delimiter arrives", () => {
  const parser = new SSEParser(); assert.deepEqual(parser.feed('event: delta\ndata: {"text":"x"}\n'), []);
  assert.deepEqual(parser.feed("\n"), [{ event: "delta", data: '{"text":"x"}' }]);
});
