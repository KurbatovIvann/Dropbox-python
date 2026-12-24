import js from "@eslint/js";
import pluginQuery from "@tanstack/eslint-plugin-query";
import prettier from "eslint-config-prettier";
import boundaries from "eslint-plugin-boundaries";
import jsxA11y from "eslint-plugin-jsx-a11y";
import reactHooks from "eslint-plugin-react-hooks";
import { defineConfig } from "eslint/config";
import globals from "globals";
import tseslint from "typescript-eslint";

// Architecture boundaries (ADR-004: code organised by feature).
// Dependencies flow app -> routes -> features -> components -> lib, never back.
const layers = [
  {
    from: { element: { type: "entry" } },
    allow: { to: { element: { types: ["app"] } } },
  },
  {
    from: { element: { type: "app" } },
    allow: { to: { element: { types: ["app", "routes", "components", "lib"] } } },
  },
  {
    from: { element: { type: "routes" } },
    allow: { to: { element: { types: ["routes", "feature", "components", "lib"] } } },
  },
  {
    // A feature may use its own files, shared components and lib, never another feature.
    from: { element: { type: "feature" } },
    allow: {
      to: {
        element: {
          types: ["components", "lib"],
        },
      },
    },
  },
  {
    from: { element: { type: "feature" } },
    allow: {
      to: {
        element: {
          type: "feature",
          captured: { feature: "{{ from.element.captured.feature }}" },
        },
      },
    },
  },
  {
    from: { element: { type: "components" } },
    allow: { to: { element: { types: ["components", "lib"] } } },
  },
  { from: { element: { type: "lib" } }, allow: { to: { element: { types: ["lib"] } } } },
];
// Tests may also use the shared test setup, which opens the whole app.
const testLayers = [
  ...layers,
  { allow: { to: { element: { types: ["test"] } } } },
  { from: { element: { type: "test" } }, allow: { to: { element: { types: ["app", "lib"] } } } },
];

export default defineConfig(
  { ignores: ["dist", "coverage", "playwright-report", "test-results", "src/**/*.gen.ts"] },
  js.configs.recommended,
  tseslint.configs.strictTypeChecked,
  tseslint.configs.stylisticTypeChecked,
  {
    languageOptions: {
      ecmaVersion: 2023,
      globals: globals.browser,
      parserOptions: {
        projectService: { allowDefaultProject: ["eslint.config.js"] },
        tsconfigRootDir: import.meta.dirname,
      },
    },
  },
  reactHooks.configs.flat["recommended-latest"],
  jsxA11y.flatConfigs.strict,
  ...pluginQuery.configs["flat/recommended"],
  {
    files: ["src/**/*.{ts,tsx}"],
    plugins: { boundaries },
    settings: {
      "import/resolver": { typescript: { alwaysTryTypes: true } },
      // Root files (main.tsx, generated routeTree.gen.ts) stay outside the element graph.
      "boundaries/include": ["src/*/**/*"],
      "boundaries/elements": [
        { type: "app", pattern: "src/app", partialMatch: false },
        { type: "routes", pattern: "src/routes", partialMatch: false },
        { type: "feature", pattern: "src/features/*", partialMatch: false, capture: ["feature"] },
        { type: "components", pattern: "src/components", partialMatch: false },
        { type: "lib", pattern: "src/lib", partialMatch: false },
        { type: "test", pattern: "src/test", partialMatch: false },
      ],
    },
    rules: {
      "boundaries/no-unknown-files": "error",
      "boundaries/dependencies": [
        "error",
        {
          default: "disallow",
          policies: layers,
        },
      ],
    },
  },
  {
    files: ["src/**/*.test.{ts,tsx}", "src/test/**"],
    rules: {
      "boundaries/dependencies": ["error", { default: "disallow", policies: testLayers }],
    },
  },
  {
    rules: {
      // The strict preset, except that a number in a text is fine. Options that are left out are allowed.
      "@typescript-eslint/restrict-template-expressions": [
        "error",
        {
          allowNumber: true,
          allowAny: false,
          allowBoolean: false,
          allowNever: false,
          allowNullish: false,
          allowRegExp: false,
        },
      ],
    },
  },
  {
    files: ["*.config.{ts,js}", "e2e/**/*.ts", "dev/**/*.ts"],
    languageOptions: { globals: globals.node },
  },
  {
    // Plain JS config: plugins without types would trip the type-aware rules.
    files: ["**/*.js"],
    extends: [tseslint.configs.disableTypeChecked],
  },
  prettier,
);
