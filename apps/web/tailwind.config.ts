import type { Config } from "tailwindcss";

const colorNames = [
  "canvas", "surface", "workbench", "stripe", "sidebar", "sidebar-tile", "ink",
  "secondary", "muted-small", "border", "hover", "action", "accent", "link", "tint",
  "success", "mint", "warning", "wheat", "blue", "ice", "violet", "lilac",
  "canvas-accent", "chart-blue", "brand-burgundy", "brand-background",
  "brand-border", "toolbar-fill",
];
const colors = Object.fromEntries(colorNames.map(name => [name, `var(--${name})`]));

export default {
  content: ["./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors,
      fontFamily: { sans: ["var(--font-inter)", "sans-serif"] },
      fontSize: {
        title: ["var(--type-title)", { lineHeight: "1.2", fontWeight: "700" }],
        section: ["var(--type-section)", { lineHeight: "1.35", fontWeight: "600" }],
        subheading: ["var(--type-subheading)", { lineHeight: "1.4", fontWeight: "600" }],
        body: ["var(--type-body)", "1.6"],
        nav: ["var(--type-body)", "1.5"],
        meta: ["var(--type-meta)", "1.5"],
      },
      spacing: { grid: "var(--space)", sidebar: "var(--sidebar-width)", rail: "var(--rail-width)" },
      borderRadius: { DEFAULT: "var(--radius)", panel: "var(--panel-radius)" },
    },
  },
  plugins: [],
} satisfies Config;
