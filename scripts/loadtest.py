"""Нагрузочный прогон: 10 пользователей, смешанные запросы через gateway.

Запуск: python scripts/loadtest.py --users 10 --duration 60
Пишет результат в docs/LOAD-TEST.md (сводка) и печатает таблицу.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import time
import uuid
from collections import defaultdict
from pathlib import Path

import httpx

BASE = "http://127.0.0.1:8080"
WEB = "http://127.0.0.1:3000"
ORIGIN = "http://localhost:3000"
ROOT = Path(__file__).resolve().parent.parent


class Stats:
    def __init__(self) -> None:
        self.latencies: dict[str, list[float]] = defaultdict(list)
        self.errors: dict[str, int] = defaultdict(int)
        self.counts: dict[str, int] = defaultdict(int)

    def record(self, name: str, seconds: float, ok: bool) -> None:
        self.counts[name] += 1
        if ok:
            self.latencies[name].append(seconds)
        else:
            self.errors[name] += 1

    def summary(self) -> dict:
        rows = {}
        for name, values in self.latencies.items():
            values.sort()
            rows[name] = {
                "count": len(values),
                "errors": self.errors.get(name, 0),
                "p50": round(statistics.median(values), 3),
                "p95": round(values[int(len(values) * 0.95) - 1], 3),
                "p99": round(values[int(len(values) * 0.99) - 1], 3),
                "max": round(values[-1], 3),
            }
        return rows


async def login(client: httpx.AsyncClient) -> str:
    response = await client.post(
        f"{BASE}/v1/auth/login",
        json={"username": "admin", "password": "admin"},
        headers={"Origin": ORIGIN},
    )
    response.raise_for_status()
    cookie = "; ".join(value.split(";")[0] for value in response.headers.get_list("set-cookie"))
    return cookie


async def search(client: httpx.AsyncClient, headers: dict, stats: Stats) -> None:
    started = time.perf_counter()
    try:
        response = await client.post(
            f"{BASE}/v1/search",
            json={
                "query": random.choice(
                    [
                        "отпуск за свой счёт",
                        "командировка на один день",
                        "сколько дней отпуска без сохранения зарплаты",
                        "порядок оформления командировки",
                    ]
                ),
                "space_ids": ["hr"],
                "top_k": 3,
                "rerank": {"enabled": True, "top_n": 6, "threshold": 0.05},
                "cache": False,
            },
            headers=headers,
        )
        stats.record("search", time.perf_counter() - started, response.status_code == 200)
    except Exception:  # noqa: BLE001 - нагрузка: ошибки считаем, не падаем
        stats.record("search", time.perf_counter() - started, False)


async def documents(client: httpx.AsyncClient, headers: dict, stats: Stats) -> None:
    started = time.perf_counter()
    try:
        response = await client.get(f"{BASE}/v1/documents", params={"limit": 10}, headers=headers)
        stats.record("documents", time.perf_counter() - started, response.status_code == 200)
    except Exception:  # noqa: BLE001
        stats.record("documents", time.perf_counter() - started, False)


async def datasets(client: httpx.AsyncClient, headers: dict, stats: Stats) -> None:
    started = time.perf_counter()
    try:
        response = await client.get(f"{BASE}/v1/datasets", headers=headers)
        stats.record("datasets", time.perf_counter() - started, response.status_code == 200)
    except Exception:  # noqa: BLE001
        stats.record("datasets", time.perf_counter() - started, False)


async def wiki_page(client: httpx.AsyncClient, stats: Stats) -> None:
    started = time.perf_counter()
    try:
        response = await client.get(f"{WEB}/wiki")
        stats.record("web-wiki", time.perf_counter() - started, response.status_code == 200)
    except Exception:  # noqa: BLE001
        stats.record("web-wiki", time.perf_counter() - started, False)


async def create_session(client: httpx.AsyncClient, headers: dict) -> str | None:
    for _ in range(20):
        response = await client.post(
            f"{BASE}/v1/sessions",
            json={"title": "load", "space_ids": ["hr"]},
            headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        )
        if response.status_code == 201:
            return response.json()["id"]
        await asyncio.sleep(0.5)
    return None


async def chat(client: httpx.AsyncClient, headers: dict, stats: Stats, semaphore: asyncio.Semaphore, session_id: str) -> None:
    async with semaphore:
        started = time.perf_counter()
        try:
            async with client.stream(
                "POST",
                f"{BASE}/v1/sessions/{session_id}/messages",
                json={"content": "Сколько дней отпуска без сохранения зарплаты?"},
                headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
            ) as response:
                events = []
                async for line in response.aiter_lines():
                    if line.startswith("event:"):
                        events.append(line.split(":", 1)[1].strip())
            outcome = "answer" if "delta" in events else ("no_answer" if "no_answer" in events else "error")
            stats.record(f"chat-{outcome}", time.perf_counter() - started, response.status_code == 200)
        except Exception:  # noqa: BLE001
            stats.record("chat", time.perf_counter() - started, False)


async def worker(name: int, duration: float, stats: Stats, chat_semaphore: asyncio.Semaphore) -> None:
    async with httpx.AsyncClient(timeout=120.0) as client:
        cookie = await login(client)
        headers = {"Origin": ORIGIN, "Cookie": cookie}
        session_id = await create_session(client, headers)
        deadline = time.perf_counter() + duration
        while time.perf_counter() < deadline:
            roll = random.random()
            if roll < 0.5:
                await search(client, headers, stats)
            elif roll < 0.7:
                await documents(client, headers, stats)
            elif roll < 0.82:
                await datasets(client, headers, stats)
            elif roll < 0.92:
                await wiki_page(client, stats)
            else:
                await chat(client, headers, stats, chat_semaphore, session_id)


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--users", type=int, default=10)
    parser.add_argument("--duration", type=float, default=60.0)
    parser.add_argument("--chat-concurrency", type=int, default=2)
    args = parser.parse_args()

    stats = Stats()
    semaphore = asyncio.Semaphore(args.chat_concurrency)
    started = time.perf_counter()
    await asyncio.gather(
        *(worker(index, args.duration, stats, semaphore) for index in range(args.users))
    )
    elapsed = time.perf_counter() - started
    rows = stats.summary()
    total = sum(row["count"] for row in rows.values())
    errors = sum(row["errors"] for row in rows.values())

    lines = [
        "# Нагрузочный прогон",
        "",
        f"**Дата:** {time.strftime('%Y-%m-%d %H:%M')} · пользователей: {args.users} · "
        f"длительность: {args.duration:.0f} с · чат-параллелизм: {args.chat_concurrency}",
        "",
        f"Всего запросов: **{total}**, ошибок: **{errors}**, RPS: **{total / elapsed:.1f}**",
        "",
        "| Сценарий | Запросов | Ошибок | p50, с | p95, с | p99, с | max, с |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for name, row in sorted(rows.items(), key=lambda item: -item[1]["count"]):
        lines.append(
            f"| {name} | {row['count']} | {row['errors']} | {row['p50']} | {row['p95']} | "
            f"{row['p99']} | {row['max']} |"
        )
    lines += [
        "",
        "## Конфигурация",
        "",
        "- gateway 8080, retrieval 8084 (bge-m3 + реранкер на хосте), chat 8083 → models 8086 → llama.cpp 7B Q4",
        "- поиск: hybrid, `rerank.top_n=6`, threshold 0.05, cache выключен",
        "- чат: SSE, полное вычитывание потока; одновременно не более "
        f"{args.chat_concurrency}",
    ]
    (ROOT / "docs" / "LOAD-TEST.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"requests={total} errors={errors} rps={total / elapsed:.1f} elapsed={elapsed:.1f}s")
    for name, row in rows.items():
        print(name, row)
    return 0 if errors == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
