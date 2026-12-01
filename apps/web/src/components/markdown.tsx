"use client";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import rehypeSanitize from "rehype-sanitize";
import type { Root, Element, RootContent } from "hast";
import { z } from "zod";
import { contentSchema, TocNode } from "@/lib/schemas";

type Content = z.infer<typeof contentSchema>;
function textOf(node: RootContent): string { return node.type === "text" ? node.value : "children" in node ? node.children.map(child => textOf(child as RootContent)).join("") : ""; }
function flatten(nodes: TocNode[]): TocNode[] { return nodes.flatMap(node => [node, ...flatten(node.children || [])]); }
/** Only trusted anchor metadata is inserted, after sanitizing document markup. */
export function anchorPlugin(content: Content) {
  return () => (root: Root) => {
    const blocks = root.children.filter((node): node is Element => node.type === "element");
    const assigned = new Set<string>();
    function insert(anchor: string, target?: Element) {
      const id = anchor.replace(/^#/, "");
      if (!id || assigned.has(id)) return;
      assigned.add(id);
      const span: Element = { type: "element", tagName: "span", properties: { id, className: ["wiki-anchor"] }, children: [] };
      if (target && !["table", "ul", "ol", "pre", "hr"].includes(target.tagName)) target.children.unshift(span);
      else if (target) root.children.splice(root.children.indexOf(target), 0, span);
      else root.children.push(span);
    }
    for (const entry of flatten(content.toc)) {
      const target = blocks.find(node => /^h[1-6]$/.test(node.tagName) && textOf(node).trim() === entry.title.trim());
      insert(entry.anchor, target);
    }
    for (const chunk of content.chunks) {
      const offset = chunk.char_start;
      let target = offset === undefined ? undefined : blocks.find(node => (node.position?.start.offset ?? Infinity) <= offset && (node.position?.end.offset ?? -1) > offset);
      if (!target && offset !== undefined) target = blocks.find(node => (node.position?.start.offset ?? -1) >= offset);
      if (!target) { const heading = chunk.heading_path.split(" > ").at(-1)?.trim(); target = blocks.find(node => /^h[1-6]$/.test(node.tagName) && textOf(node).trim() === heading); }
      insert(chunk.anchor, target);
    }
  };
}
export function SafeMarkdown({ children, content }: { children: string; content?: Content }) {
  return <div className="markdown"><Markdown remarkPlugins={[remarkGfm]} rehypePlugins={content ? [rehypeSanitize, anchorPlugin(content)] : [rehypeSanitize]} skipHtml components={{
    a: ({ href, children }) => <a href={href} rel="noopener noreferrer" target={href?.startsWith("http") ? "_blank" : undefined}>{children}</a>,
    // Documents cannot make the browser contact external image hosts.
    img: ({ alt }) => <span className="meta">{alt ? `Изображение: ${alt}` : "Изображение"}</span>,
  }}>{children}</Markdown></div>;
}
