/**
 * ESLint 扁平配置。
 *
 * `package.json` 里一直有 `"lint": "eslint ."`，但仓库里既没有 eslint 依赖也没有
 * 配置文件 —— 跑它得到的是「命令找不到」。CI 也不跑它，所以这件事一直没暴露。
 *
 * ## 与 tsc 的分工
 *
 * 类型的事全归 `npm run typecheck`（`strict` + `noUncheckedIndexedAccess`），
 * 这里**不开** typescript-eslint 的 type-checked 规则集：那需要在 lint 时再建一次
 * 完整的类型程序，把一条几百毫秒的检查变成十几秒，换来的大部分结论 tsc 已经给过了。
 *
 * 留给 eslint 的是类型系统看不见的那些：hooks 的依赖数组、react-refresh 的导出
 * 约束、`no-unused-vars` 里 tsc 不管的那部分。
 */

import js from "@eslint/js";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import globals from "globals";
import tseslint from "typescript-eslint";

export default tseslint.config(
  {
    // 生成物不 lint —— 它由 `npm run gen:api` 覆盖写，改它没有意义
    ignores: ["dist", "src/lib/api-schema.d.ts"],
  },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    files: ["**/*.{ts,tsx}"],
    languageOptions: {
      ecmaVersion: 2022,
      globals: globals.browser,
    },
    plugins: {
      "react-hooks": reactHooks,
      "react-refresh": reactRefresh,
    },
    rules: {
      ...reactHooks.configs.recommended.rules,
      "react-refresh/only-export-components": ["warn", { allowConstantExport: true }],
      // `_` 开头的形参是「刻意不用」的写法（重放策略、事件回调），
      // 报它只会逼出一堆 eslint-disable 注释
      "@typescript-eslint/no-unused-vars": [
        "error",
        { argsIgnorePattern: "^_", varsIgnorePattern: "^_" },
      ],
    },
  },
);
