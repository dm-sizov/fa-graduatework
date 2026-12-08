import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      fontFamily: {
        sans: [
          "ui-sans-serif",
          "system-ui",
          "-apple-system",
          '"Segoe UI"',
          "Roboto",
          '"Helvetica Neue"',
          "Arial",
          '"Noto Sans"',
          "sans-serif",
        ],
      },
      colors: {
        canvas: "#F7F9FB",
        surface: "#FFFFFF",
        "surface-subtle": "#F1F5F9",
        border: "#E2E8F0",
        "border-strong": "#CBD5E1",
        ink: "#0F172A",
        "ink-secondary": "#475569",
        "ink-muted": "#64748B",
        accent: "#0F766E",
        "accent-hover": "#115E59",
        "accent-soft": "#F0FDFA",
        "accent-border": "#99F6E4",
        clinical: {
          ok: {
            text: "#15803D",
            bg: "#F0FDF4",
            border: "#BBF7D0",
          },
          watch: {
            text: "#B45309",
            bg: "#FFFBEB",
            border: "#FDE68A",
          },
          contact: {
            text: "#C2410C",
            bg: "#FFF7ED",
            border: "#FED7AA",
          },
          urgent: {
            text: "#B91C1C",
            bg: "#FEF2F2",
            border: "#FECACA",
          },
          neutral: {
            text: "#334155",
            bg: "#F1F5F9",
            border: "#E2E8F0",
          },
        },
      },
      boxShadow: {
        xs: "0 1px 2px 0 rgba(15, 23, 42, 0.04)",
        modal:
          "0 12px 32px -4px rgba(15, 23, 42, 0.10), 0 4px 12px -2px rgba(15, 23, 42, 0.04)",
      },
    },
  },
  plugins: [],
};

export default config;
