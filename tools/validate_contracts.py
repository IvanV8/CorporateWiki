"""Минимальный YAML-валидатор для контрактов (без внешних зависимостей).

Поддерживает подмножество, использованное в contracts/: блочные мапы и списки,
flow-коллекции, кавычки, блочные скаляры (| >), комментарии.
Проверяет: корректность отступов/структуры, дубликаты ключей, разрешимость $ref,
валидность JSON-схем и наличие внешних ссылок.
"""

import json
import os
import re
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(os.path.dirname(BASE), "contracts")


class YamlError(Exception):
    pass


def strip_comment(s):
    out, quote = [], None
    for i, ch in enumerate(s):
        if quote:
            out.append(ch)
            if ch == quote:
                quote = None
        else:
            if ch in "\"'":
                quote = ch
                out.append(ch)
            elif ch == "#" and (i == 0 or s[i - 1] in " \t"):
                break
            else:
                out.append(ch)
    return "".join(out).rstrip()


class Flow:
    def __init__(self, text):
        self.s = text
        self.i = 0

    def ws(self):
        while self.i < len(self.s) and self.s[self.i] in " \t\n":
            self.i += 1

    def parse(self):
        self.ws()
        v = self.value()
        self.ws()
        if self.i != len(self.s):
            raise YamlError("trailing flow data: %r" % self.s[self.i:])
        return v

    def key(self):
        self.ws()
        if self.s[self.i] in "\"'":
            return self.value()
        start = self.i
        while self.i < len(self.s) and self.s[self.i] != ":":
            self.i += 1
        return self.s[start:self.i].strip()

    def value(self):
        self.ws()
        if self.i >= len(self.s):
            return ""
        c = self.s[self.i]
        if c == "{":
            return self.mapping()
        if c == "[":
            return self.sequence()
        if c in "\"'":
            q = c
            self.i += 1
            buf = []
            while self.i < len(self.s) and self.s[self.i] != q:
                if self.s[self.i] == "\\" and q == '"':
                    buf.append(self.s[self.i:self.i + 2])
                    self.i += 2
                else:
                    buf.append(self.s[self.i])
                    self.i += 1
            if self.i >= len(self.s):
                raise YamlError("unterminated quoted scalar")
            self.i += 1
            return "".join(buf)
        start = self.i
        while self.i < len(self.s) and self.s[self.i] not in ",}]":
            self.i += 1
        return self.s[start:self.i].strip()

    def mapping(self):
        self.i += 1
        out = {}
        while True:
            self.ws()
            if self.i >= len(self.s):
                raise YamlError("unterminated flow mapping")
            if self.s[self.i] == "}":
                self.i += 1
                return out
            k = self.key()
            self.ws()
            if self.i >= len(self.s) or self.s[self.i] != ":":
                raise YamlError("expected ':' in flow mapping near %r" % self.s[self.i:])
            self.i += 1
            out[k] = self.value()
            self.ws()
            if self.i >= len(self.s):
                raise YamlError("unterminated flow mapping")
            if self.s[self.i] == ",":
                self.i += 1
                continue
            if self.s[self.i] == "}":
                self.i += 1
                return out
            raise YamlError("unexpected %r in flow mapping" % self.s[self.i])

    def sequence(self):
        self.i += 1
        out = []
        while True:
            self.ws()
            if self.i >= len(self.s):
                raise YamlError("unterminated flow sequence")
            if self.s[self.i] == "]":
                self.i += 1
                return out
            out.append(self.value())
            self.ws()
            if self.i >= len(self.s):
                raise YamlError("unterminated flow sequence")
            if self.s[self.i] == ",":
                self.i += 1
                continue
            if self.s[self.i] == "]":
                self.i += 1
                return out
            raise YamlError("unexpected %r in flow sequence" % self.s[self.i])


def scalar(text):
    t = text.strip()
    if t in ("", "~", "null", "Null", "NULL"):
        return None
    if t in ("true", "True", "TRUE"):
        return True
    if t in ("false", "False", "FALSE"):
        return False
    if re.fullmatch(r"-?\d+", t):
        return int(t)
    if re.fullmatch(r"-?\d+\.\d+", t):
        return float(t)
    if t[0] in "{[":
        return Flow(t).parse()
    if t[0] in "\"'":
        f = Flow(t)
        v = f.parse()
        return v
    return t


class Parser:
    def __init__(self, text, name):
        self.name = name
        self.raw = text.split("\n")
        self.records = []
        for lineno, line in enumerate(self.raw):
            if "\t" in line:
                raise YamlError("%s:%d: TAB-символ в отступе" % (name, lineno + 1))
            stripped = strip_comment(line)
            if not stripped.strip():
                continue
            indent = len(stripped) - len(stripped.lstrip(" "))
            self.records.append({"indent": indent, "text": stripped.strip(), "line": lineno})
        self.i = 0

    def error(self, msg, rec=None):
        rec = rec or (self.records[self.i] if self.i < len(self.records) else None)
        where = "%s:%d" % (self.name, rec["line"] + 1) if rec else self.name
        raise YamlError("%s: %s" % (where, msg))

    def parse(self):
        if not self.records:
            return None
        val, i = self.node(0, self.records[0]["indent"])
        if i != len(self.records):
            self.error("не разобрано до конца (лишний блок с отступом %d)" % self.records[i]["indent"])
        return val

    def node(self, i, indent):
        rec = self.records[i]
        if rec["indent"] != indent:
            self.error("ожидался отступ %d, получен %d" % (indent, rec["indent"]), rec)
        if rec["text"] == "-" or rec["text"].startswith("- "):
            return self.seq(i, indent)
        return self.mapping(i, indent)

    def seq(self, i, indent):
        out = []
        while i < len(self.records):
            rec = self.records[i]
            if rec["indent"] != indent or not (rec["text"] == "-" or rec["text"].startswith("- ")):
                break
            rest = rec["text"][1:].lstrip()
            if rest == "":
                if i + 1 < len(self.records) and self.records[i + 1]["indent"] > indent:
                    val, i = self.node(i + 1, self.records[i + 1]["indent"])
                else:
                    val, i = None, i + 1
                out.append(val)
                continue
            # элемент-мапа: подменяем запись на виртуальную с отступом indent+2
            virtual = {"indent": indent + 2, "text": rest, "line": rec["line"]}
            self.records[i] = virtual
            if self.looks_like_mapping(rest):
                val, i = self.mapping(i, indent + 2)
            else:
                val = scalar(rest)
                i += 1
            out.append(val)
        return out, i

    @staticmethod
    def looks_like_mapping(rest):
        if not rest or rest[0] in "{[\"'":
            return False
        quote = None
        for pos, ch in enumerate(rest):
            if quote:
                if ch == quote:
                    quote = None
                continue
            if ch in "\"'":
                quote = ch
            elif ch == ":" and (pos + 1 == len(rest) or rest[pos + 1] == " "):
                return True
        return False

    def mapping(self, i, indent):
        out = {}
        while i < len(self.records):
            rec = self.records[i]
            if rec["indent"] < indent:
                break
            if rec["indent"] > indent:
                self.error("неожиданный отступ %d (ожидался %d)" % (rec["indent"], indent), rec)
            if rec["text"] == "-" or rec["text"].startswith("- "):
                break
            key, rest = self.split_key(rec)
            if key in out:
                self.error("дубликат ключа %r" % key, rec)
            if rest == "":
                if i + 1 < len(self.records) and self.records[i + 1]["indent"] > indent:
                    val, i = self.node(i + 1, self.records[i + 1]["indent"])
                elif (i + 1 < len(self.records) and self.records[i + 1]["indent"] == indent
                      and (self.records[i + 1]["text"] == "-" or self.records[i + 1]["text"].startswith("- "))):
                    val, i = self.seq(i + 1, indent)
                else:
                    val, i = None, i + 1
                out[key] = val
            elif rest[0] in "|>":
                val, i = self.block_scalar(i, indent, rest)
                out[key] = val
            else:
                try:
                    out[key] = scalar(rest)
                except YamlError as exc:
                    self.error("flow-значение: %s (%r)" % (exc, rest[:80]), rec)
                i += 1
        return out, i

    def split_key(self, rec):
        text = rec["text"]
        if text[0] in "\"'":
            quote = text[0]
            end = 1
            while end < len(text) and text[end] != quote:
                end += 1
            if end >= len(text):
                self.error("незакрытая кавычка в ключе", rec)
            key = text[1:end]
            after = text[end + 1:]
            if not after.startswith(":"):
                self.error("после ключа ожидалось ':'", rec)
            return key, after[1:].strip()
        idx = -1
        for pos in range(len(text)):
            if text[pos] == ":" and (pos + 1 == len(text) or text[pos + 1] == " "):
                idx = pos
                break
        if idx < 0:
            self.error("строка не является парой key: value", rec)
        return text[:idx].strip(), text[idx + 1:].strip()

    def block_scalar(self, i, indent, marker):
        start_line = self.records[i]["line"] + 1
        j = start_line
        collected = []
        while j < len(self.raw):
            line = self.raw[j]
            if line.strip() == "":
                collected.append("")
                j += 1
                continue
            line_indent = len(line) - len(line.lstrip(" "))
            if line_indent <= indent:
                break
            collected.append(line)
            j += 1
        while i < len(self.records) and self.records[i]["line"] < j:
            i += 1
        return "\n".join(collected).strip("\n"), i


def resolve_pointer(doc, pointer, where):
    if pointer in ("", "#"):
        return doc
    if not pointer.startswith("#/"):
        return None
    node = doc
    for part in pointer[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(node, list):
            node = node[int(part)]
        elif isinstance(node, dict) and part in node:
            node = node[part]
        else:
            raise YamlError("%s: неразрешимый $ref %r (нет %r)" % (where, pointer, part))
    return node


def walk_refs(node, doc, where, seen):
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "$ref" and isinstance(v, str):
                resolve_pointer(doc, v, where)
                seen.add(v)
            else:
                walk_refs(v, doc, where, seen)
    elif isinstance(node, list):
        for v in node:
            walk_refs(v, doc, where, seen)


def lint_openapi(doc, rel):
    problems = []
    if not isinstance(doc.get("paths"), dict):
        problems.append("%s: нет paths" % rel)
        return problems
    op_ids = {}
    methods = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
    for path, item in doc["paths"].items():
        if not isinstance(item, dict):
            problems.append("%s: путь %r не мапа" % (rel, path))
            continue
        if not path.startswith("/"):
            problems.append("%s: путь %r не начинается с /" % (rel, path))
        for method, op in item.items():
            if method not in methods:
                continue
            if not isinstance(op, dict):
                problems.append("%s: %s %s — операция не мапа" % (rel, method, path))
                continue
            oid = op.get("operationId")
            if not oid:
                problems.append("%s: %s %s без operationId" % (rel, method.upper(), path))
            elif oid in op_ids:
                problems.append("%s: дубликат operationId %r" % (rel, oid))
            else:
                op_ids[oid] = "%s %s" % (method.upper(), path)
            if not op.get("responses"):
                problems.append("%s: %s %s без responses" % (rel, method.upper(), path))
    return problems


def lint_asyncapi(doc, rel):
    problems = []
    channels = doc.get("channels") or {}
    ops = doc.get("operations") or {}
    for name, op in ops.items():
        ref = (op or {}).get("channel", {}).get("$ref", "")
        target = ref.split("/")[-1]
        if target and target not in channels:
            problems.append("%s: операция %r ссылается на неизвестный канал %r" % (rel, name, target))
    for name, ch in channels.items():
        if not (ch or {}).get("address"):
            problems.append("%s: канал %r без address" % (rel, name))
    return problems


def main():
    errors = []
    parsed = {}
    yaml_files = []
    for sub in ("openapi", "."):
        d = os.path.join(ROOT, sub)
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            if f.endswith((".yaml", ".yml")):
                yaml_files.append(os.path.join(d, f))

    for path in yaml_files:
        rel = os.path.relpath(path, ROOT)
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            if "\r" in text:
                raise YamlError("%s: CRLF line endings" % rel)
            doc = Parser(text, rel).parse()
            parsed[path] = doc
        except YamlError as exc:
            errors.append(str(exc))

    for path, doc in parsed.items():
        rel = os.path.relpath(path, ROOT)
        if isinstance(doc, dict) and "openapi" in doc:
            errors.extend(lint_openapi(doc, rel))
        if isinstance(doc, dict) and "asyncapi" in doc:
            errors.extend(lint_asyncapi(doc, rel))
        try:
            walk_refs(doc, doc, rel, set())
        except YamlError as exc:
            errors.append(str(exc))
        # внешние ссылки на схемы
        def check_external(node):
            if isinstance(node, dict):
                for k, v in node.items():
                    if k == "$ref" and isinstance(v, str) and not v.startswith("#"):
                        target = os.path.normpath(os.path.join(os.path.dirname(path), v))
                        if not os.path.exists(target):
                            errors.append("%s: нет файла по ссылке %s" % (rel, v))
                    else:
                        check_external(v)
            elif isinstance(node, list):
                for v in node:
                    check_external(v)
        check_external(doc)

    json_files = []
    schema_dir = os.path.join(ROOT, "schemas")
    if os.path.isdir(schema_dir):
        for f in sorted(os.listdir(schema_dir)):
            if f.endswith(".json"):
                json_files.append(os.path.join(schema_dir, f))
    for path in json_files:
        rel = os.path.relpath(path, ROOT)
        try:
            with open(path, encoding="utf-8") as fh:
                schema = json.load(fh)
        except Exception as exc:  # noqa: BLE001
            errors.append("%s: невалидный JSON: %s" % (rel, exc))
            continue
        if schema.get("type") != "object":
            errors.append("%s: корень схемы должен быть object" % rel)
        if "$id" not in schema:
            errors.append("%s: отсутствует $id" % rel)

    # сверка ссылок asyncapi -> schemas
    asyncapi = parsed.get(os.path.join(ROOT, "asyncapi.yaml"))
    if isinstance(asyncapi, dict):
        refs = re.findall(r"\./schemas/([A-Za-z0-9_.\-]+\.json)",
                          json.dumps(asyncapi))
        for name in refs:
            if not os.path.exists(os.path.join(ROOT, "schemas", name)):
                errors.append("asyncapi.yaml: ссылка на отсутствующую схему %s" % name)

    print("YAML-файлов: %d, JSON-схем: %d" % (len(parsed), len(json_files)))
    if errors:
        print("\nОШИБКИ (%d):" % len(errors))
        for e in errors:
            print(" -", e)
        return 1
    print("OK: структура и ссылки корректны")
    return 0


if __name__ == "__main__":
    sys.exit(main())
