"use client";
import { ErrorState } from "@/components/ui";
export default function ErrorPage({ error, reset }: { error: Error; reset: () => void }) { return <><h1>Не удалось открыть страницу</h1><ErrorState error={error} retry={reset} /></>; }
