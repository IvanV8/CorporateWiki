import type { Metadata } from "next";
import { Shell } from "@/components/shell";
import "./globals.css";
export const metadata: Metadata = { title: { default: "Consultant — база знаний", template: "%s · Consultant" }, description: "Корпоративная библиотека и ответы с источниками" };
export default function Layout({ children }: { children: React.ReactNode }) { return <html lang="ru" suppressHydrationWarning><body><Shell>{children}</Shell></body></html>; }
