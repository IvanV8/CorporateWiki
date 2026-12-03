"""Подключает локальный набор иконок (lucide-static) и убирает lucide-react.

1. Генерирует apps/web/src/components/icon.tsx со списком имён.
2. Заменяет импорты/JSX lucide-react на <Icon name="kebab-case" />.

Запуск: python scripts/add_icons.py
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "apps" / "web"
ICONS = WEB / "public" / "icons"

COMPONENT = '''"use client";

import type {{ CSSProperties }} from "react";

// Локальный набор иконок (lucide-static v1.87), лежит в public/icons.
// Красится через CSS-маску: цвет наследуется от currentColor.
const ICONS = [
{names},
] as const;

export type IconName = (typeof ICONS)[number];

export function Icon({{ name, size = 16, className }}: {{ name: IconName; size?: number; className?: string }}) {{
  const style: CSSProperties = {{
    width: size,
    height: size,
    backgroundColor: "currentColor",
    WebkitMaskImage: `url(/icons/${{name}}.svg)`,
    maskImage: `url(/icons/${{name}}.svg)`,
    WebkitMaskRepeat: "no-repeat",
    maskRepeat: "no-repeat",
    WebkitMaskPosition: "center",
    maskPosition: "center",
    WebkitMaskSize: "contain",
    maskSize: "contain",
    display: "inline-block",
    flex: "none",
  }};
  return <span aria-hidden="true" className={{className}} style={{style}} />;
}}
'''

MAPPING = {
    "RefreshCw": "refresh-cw", "Trash2": "trash-2", "Upload": "upload",
    "ArrowLeft": "arrow-left", "Clock3": "clock-3", "Search": "search",
    "ArrowUpRight": "arrow-up-right", "Download": "download",
    "MessagesSquare": "messages-square", "Plus": "plus", "Send": "send",
    "FileText": "file-text", "BookOpen": "book-open", "History": "history",
    "Files": "files", "ScanSearch": "scan-search", "Database": "database",
    "GraduationCap": "graduation-cap", "ListChecks": "list-checks",
    "Boxes": "boxes", "ShieldCheck": "shield-check", "Users": "users",
    "Settings": "settings", "LogOut": "log-out", "ChevronRight": "chevron-right",
    "PanelLeft": "panel-left", "Sparkles": "sparkles", "Folder": "folder",
    "ArrowRight": "arrow-right",
}


def build_component() -> int:
    icons = sorted(path.stem for path in ICONS.glob("*.svg"))
    names = ",\n".join(f'  "{name}"' for name in icons)
    (WEB / "src" / "components" / "icon.tsx").write_text(
        COMPONENT.format(names=names), encoding="utf-8"
    )
    return len(icons)


def strip_stroke_width(attributes: str) -> str:
    return re.sub(r"\s*strokeWidth=\{[^}]*\}", "", attributes)


def replace_usages() -> list[str]:
    changed: list[str] = []
    for source in (WEB / "src").rglob("*.tsx"):
        text = source.read_text(encoding="utf-8")
        if "lucide-react" not in text:
            continue
        imports = re.findall(r'import \{([^}]+)\} from "lucide-react";', text)
        used = [name.strip() for name in imports[0].split(",")] if imports else []
        text = re.sub(r'import \{[^}]+\} from "lucide-react";', 'import { Icon } from "./icon";', text)
        for component in used:
            target = MAPPING[component]
            pattern = re.compile(rf"<{component}\b([^>]*?)/>")
            text = pattern.sub(
                lambda match: f'<Icon name="{target}"{strip_stroke_width(match.group(1))}/>',
                text,
            )
        source.write_text(text, encoding="utf-8")
        changed.append(source.name)
    return changed


if __name__ == "__main__":
    count = build_component()
    files = replace_usages()
    print(f"icon.tsx: {count} иконок")
    print("обновлены:", ", ".join(files) if files else "нет файлов с lucide-react")
