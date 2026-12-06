import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

const eslintConfig = defineConfig([
  ...nextVitals,
  ...nextTs,
  // Override default ignores of eslint-config-next.
  globalIgnores([
    // Default ignores of eslint-config-next:
    ".next/**",
    "out/**",
    "build/**",
    "next-env.d.ts",
    // Not app code: one-off marketing/archive scripts (CommonJS, never shipped).
    "docs/**",
    "archive/**",
  ]),
  {
    // Baseline for CI adoption (2026-12-05, docs/DEVOPS_PLAN.md). These React
    // Compiler rules arrived with eslint-config-next 16 and flag 12 existing
    // spots in working code. Fixing them changes component logic, which needs
    // in-browser verification, so they're warnings (visible, not blocking)
    // until fixed. Flip back to "error" once `npx eslint .` shows none.
    rules: {
      "react-hooks/set-state-in-effect": "warn",
      "react-hooks/immutability": "warn",
      "react-hooks/preserve-manual-memoization": "warn",
      // Convention: a leading underscore marks a deliberately unused name
      // (e.g. `{ html: _html, ...meta }` to omit a field).
      "@typescript-eslint/no-unused-vars": [
        "warn",
        { argsIgnorePattern: "^_", varsIgnorePattern: "^_", destructuredArrayIgnorePattern: "^_" },
      ],
    },
  },
]);

export default eslintConfig;
