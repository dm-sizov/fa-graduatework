import js from "@eslint/js";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import tseslint from "typescript-eslint";

export default tseslint.config(
  { ignores: ["dist", "node_modules", "src/api/schema.d.ts"] },
  {
    extends: [js.configs.recommended, ...tseslint.configs.recommended],
    files: ["src/**/*.{ts,tsx}"],
    languageOptions: {
      ecmaVersion: 2022,
    },
    plugins: {
      "react-hooks": reactHooks,
      "react-refresh": reactRefresh,
    },
    rules: {
      ...reactHooks.configs.recommended.rules,
      "react-hooks/exhaustive-deps": "error",
      "react-refresh/only-export-components": [
        "error",
        { allowConstantExport: true },
      ],
      "@typescript-eslint/no-explicit-any": "error",
      "@typescript-eslint/no-non-null-assertion": "error",
      "@typescript-eslint/consistent-type-imports": "error",
      "@typescript-eslint/ban-ts-comment": [
        "error",
        {
          "ts-ignore": true,
          "ts-nocheck": true,
          "ts-expect-error": true,
        },
      ],
      "no-restricted-globals": [
        "error",
        {
          name: "localStorage",
          message: "Browser storage is forbidden; keep CSRF token in memory.",
        },
        {
          name: "sessionStorage",
          message: "Browser storage is forbidden; keep CSRF token in memory.",
        },
      ],
      "no-restricted-properties": [
        "error",
        {
          object: "window",
          property: "localStorage",
          message: "Browser storage is forbidden; keep CSRF token in memory.",
        },
        {
          object: "window",
          property: "sessionStorage",
          message: "Browser storage is forbidden; keep CSRF token in memory.",
        },
        {
          object: "globalThis",
          property: "localStorage",
          message: "Browser storage is forbidden; keep CSRF token in memory.",
        },
        {
          object: "globalThis",
          property: "sessionStorage",
          message: "Browser storage is forbidden; keep CSRF token in memory.",
        },
        {
          object: "self",
          property: "localStorage",
          message: "Browser storage is forbidden; keep CSRF token in memory.",
        },
        {
          object: "self",
          property: "sessionStorage",
          message: "Browser storage is forbidden; keep CSRF token in memory.",
        },
      ],
      "no-restricted-syntax": [
        "error",
        {
          selector: "JSXAttribute[name.name='dangerouslySetInnerHTML']",
          message: "dangerouslySetInnerHTML is forbidden.",
        },
      ],
    },
  },
  {
    files: ["src/api/auth.tsx", "src/__tests__/**/*.{ts,tsx}"],
    rules: {
      "react-refresh/only-export-components": "off",
    },
  },
);
