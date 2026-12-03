import type { Config } from "tailwindcss";
const colors = Object.fromEntries(["canvas", "sidebar", "ink", "secondary", "border", "hover", "action", "accent", "link", "tint", "success", "mint", "warning", "wheat", "blue", "ice", "violet", "lilac"].map(name => [name, `var(--${name})`]));
export default { content: ["./src/**/*.{ts,tsx}"], theme: { extend: {
  colors, fontFamily: { sans: ["var(--font-inter)", "sans-serif"] },
  fontSize: { title: ["40px", { lineHeight: "1.2", fontWeight: "600" }], section: ["24px", { lineHeight: "1.4", fontWeight: "600" }], subheading: ["18px", { lineHeight: "1.5", fontWeight: "600" }], body: ["16px", "1.6"], nav: ["14px", "1.5"], meta: ["12px", "1.5"] },
  spacing: { grid: "4px", sidebar: "256px", rail: "320px" }, borderRadius: { DEFAULT: "6px", panel: "6px" },
} }, plugins: [] } satisfies Config;
