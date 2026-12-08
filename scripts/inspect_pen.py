"""Инвентаризация дизайна из файла .pen (Pencil v2).

Печатает структуру (страницы, экраны, размеры), типографику, палитру и ключевой
текст экранов. Результат сохраняется в docs/DESIGN-INVENTORY.md.

Запуск: python scripts/inspect_pen.py "F:\\Corporate wiki\\Corporate Wiki AI.pen"
"""

from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT = Path(r"F:\Corporate wiki\Corporate Wiki AI.pen")


def walk(node: dict):
    yield node
    for child in node.get("children") or []:
        yield from walk(child)


def texts_of(frame: dict, limit: int = 24) -> list[str]:
    out: list[str] = []
    for node in walk(frame):
        if node.get("type") == "text":
            content = (node.get("content") or "").strip()
            if content:
                out.append(content)
        if len(out) >= limit:
            break
    return out


def main() -> int:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT
    data = json.loads(path.read_text(encoding="utf-8"))
    nodes = list(walk(data))

    types = collections.Counter(n.get("type") for n in nodes)
    pages = [n for n in nodes if n.get("type") == "page"]

    fonts: collections.Counter = collections.Counter()
    sizes: collections.Counter = collections.Counter()
    fills: collections.Counter = collections.Counter()
    for node in nodes:
        if node.get("type") == "text":
            fonts[str(node.get("fontFamily"))] += 1
            sizes[str(node.get("fontSize"))] += 1
        fill = node.get("fill")
        if isinstance(fill, str):
            fills[fill] += 1
        elif isinstance(fill, list):
            for item in fill:
                if isinstance(item, str):
                    fills[item] += 1

    lines: list[str] = []
    lines.append("# Инвентаризация дизайна (Corporate Wiki AI.pen)\n")
    lines.append(f"Источник: `{path}` · версия `{data.get('version')}` · узлов: {len(nodes)}\n")
    lines.append("## Состав файла\n")
    lines.append(f"Типы узлов: `{dict(types)}`\n")
    lines.append(f"Страниц: {len(pages)}\n")
    lines.append("## Экраны\n")
    lines.append("| Страница | Экран | Размер | Текстов |")
    lines.append("|---|---|---|---|")
    for page in pages:
        for frame in page.get("children") or []:
            count = sum(1 for x in walk(frame) if x.get("type") == "text")
            lines.append(
                f"| {page.get('name')} | {frame.get('name')} | "
                f"{frame.get('width')}×{frame.get('height')} | {count} |"
            )
    lines.append("\n## Типографика\n")
    lines.append("Шрифты: " + ", ".join(f"{k} ({v})" for k, v in fonts.most_common(8)))
    lines.append("\nРазмеры: " + ", ".join(f"{k}px ({v})" for k, v in sizes.most_common(12)))
    lines.append("\n## Палитра (по использованиям)\n")
    for value, count in fills.most_common(20):
        lines.append(f"- `{value}` — {count}")
    lines.append("\n## Текст экранов\n")
    for page in pages:
        lines.append(f"\n### {page.get('name')}\n")
        for frame in page.get("children") or []:
            sample = texts_of(frame)
            lines.append(f"**{frame.get('name')}**")
            lines.append(" · ".join(sample) if sample else "_(без текста)_")
            lines.append("")

    target = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "docs" / "DESIGN-INVENTORY.md"
    target.write_text("\n".join(lines), encoding="utf-8")
    print(f"записано {target} ({len(lines)} строк)")
    print("страницы:", [p.get('name') for p in pages])
    print("экранов:", sum(len(p.get('children') or []) for p in pages))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
