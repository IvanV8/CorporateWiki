import type { Metadata } from "next";
import { Inter } from "next/font/google";
import { Shell } from "@/components/shell";
import "./globals.css";
export const metadata: Metadata = { title: { default: "Viipuri Arch — база знаний", template: "%s · Viipuri Arch" }, description: "Корпоративная библиотека Viipuri Arch и ответы с источниками" };
const inter = Inter({ subsets: ["latin", "cyrillic"], display: "swap", variable: "--font-inter" });
export default function Layout({ children }: { children: React.ReactNode }) { return <html lang="ru"><body className={inter.variable}><Shell>{children}</Shell></body></html>; }
