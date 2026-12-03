from __future__ import annotations

import io
from pathlib import Path

p = Path("apps/web/src/components/shell.tsx")
s = io.open(p, encoding="utf-8").read()

reps = [
    (
        'import { Icon } from "./icon";',
        'import { Icon, type IconName } from "./icon";',
    ),
    (
        'const adminLinks = [[Files, "Документы", "documents"], [ScanSearch, "Инспектор RAG", "rag"], '
        '[Database, "Студия датасетов", "datasets"], [GraduationCap, "Обучение моделей", "training"], '
        '[ListChecks, "Оценка", "evaluation"], [Boxes, "Реестр моделей", "registry"], '
        '[ShieldCheck, "Аудит", "audit"], [Users, "Пользователи и доступ", "users"], '
        '[Settings, "Настройки", "settings"]] as const;',
        'const adminLinks: readonly [IconName, string, string][] = [["files", "Документы", "documents"], '
        '["scan-search", "Инспектор RAG", "rag"], ["database", "Студия датасетов", "datasets"], '
        '["graduation-cap", "Обучение моделей", "training"], ["list-checks", "Оценка", "evaluation"], '
        '["boxes", "Реестр моделей", "registry"], ["shield-check", "Аудит", "audit"], '
        '["users", "Пользователи и доступ", "users"], ["settings", "Настройки", "settings"]];',
    ),
    (
        'function navLink(href: string, label: string, Icon: typeof BookOpen, active: boolean) '
        '{ return <Link href={href} aria-current={active ? "page" : undefined} '
        'onClick={() => setMenu(false)}><Icon aria-hidden="true" size={16} strokeWidth={1.75} />',
        'function navLink(href: string, label: string, icon: IconName, active: boolean) '
        '{ return <Link href={href} aria-current={active ? "page" : undefined} '
        'onClick={() => setMenu(false)}><Icon name={icon} size={16} />',
    ),
    ('navLink("/wiki", "Корпоративная вики", BookOpen,', 'navLink("/wiki", "Корпоративная вики", "book-open",'),
    ('navLink("/chat", "ИИ-консультант", MessagesSquare,', 'navLink("/chat", "ИИ-консультант", "messages-square",'),
    ('navLink("/chat#sessions", "История диалогов", History,', 'navLink("/chat#sessions", "История диалогов", "history",'),
]

for old, new in reps:
    assert old in s, old[:80]
    s = s.replace(old, new)

old_map = "{adminLinks.map(([Icon, label, route]) => navLink(`/admin/${route}`, label, Icon, pathname.startsWith(`/admin/${route}`)))}"
new_map = "{adminLinks.map(([icon, label, route]) => navLink(`/admin/${route}`, label, icon, pathname.startsWith(`/admin/${route}`)))}"
assert old_map in s
s = s.replace(old_map, new_map)

io.open(p, "w", encoding="utf-8").write(s)
print("shell patched")
