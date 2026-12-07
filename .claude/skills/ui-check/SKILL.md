---
name: ui-check
description: 按 zenTrade 的 CLAUDE.md（Visual Identity & UI Design + Coding Standards）检查用户可见的 UI 改动。前端 UI 改动提交前使用，或用户要求「按规范过一遍页面」时使用。
---

# UI Check — zenTrade 视觉与编码规范清单

依据是仓库根目录 `CLAUDE.md` 的「Visual Identity & UI Design」「Coding Standards」「Architectural Principles」三节。
规则有歧义时以 `CLAUDE.md` 原文为准；本清单只把高频违规点列出来。

## 硬规则（不过就改完再提交）

**风格与颜色**

- 走 shadcn/ui 的极简专业风格，不做营销式大图、装饰背景。
- 颜色用 Zinc 或 Slate 色板；背景 `bg-background`，边框 `border-border`，次要文字 `text-muted-foreground` 一类语义 token。不在页面里硬写十六进制色值或另起一套颜色。
- 层级靠边框，阴影最多 `shadow-sm`，或者不要阴影。

**圆角**

- 默认 `rounded-md` 或 `rounded-lg`，同一类元素保持一致；不写 `rounded-[..]` 之类的任意值。

**字体与语义**

- 用 Inter / Geist 系统字体，不引入新字体。
- 标题用语义化的 `h1`–`h6`，层级不跳级；页面结构用 `main` / `section` / `nav` 等语义标签。

**交互**

- 每个按钮、链接都有 hover 与 active 状态。
- 关键操作有响应式反馈动画（例如按下态、加载态），不加无意义的循环动画。

**组件与图标**

- 先查 `zentrade-app/src/components/ui/` 有没有现成的 shadcn 组件，再考虑自己写。
- 图标只用 `lucide-react`。
- 类名合并用 `cn()`（tailwind-merge），变体用 `cva`。

**编码规范**

- 组件文件 `PascalCase.tsx`，逻辑文件 `camelCase.ts`，目录 `kebab-case`。
- 命名导出（named export），结构顺序：`Props` 类型声明 → 组件逻辑 → JSX。
- 不用 `any`；Props 与接口返回都有明确的 interface。
- 默认 Server Component，只有用到 hooks 或事件监听时才加 `'use client'`。
- 首屏关键图片用 `next/image`，带 `alt`，首屏可见的加 `priority`。
- 业务模块组件放 `src/components/modules/<kebab-case>/`，通用组件放 `src/components/shared/`。
- 代码注释写中文，标识符与提交信息写英文；改完清理未使用的 import 和变量。

**页面 SEO**

- 新页面带 `title` 与 meta description（App Router 的 `metadata`），结构语义化。

## 判断项（用审美判断）

- 不是每块区域都要做成卡片；避免卡片套卡片，除非里层是重复项、弹窗或独立工具区。
- 同一角色的文字不要出现两种字号或字重。
- 交易类数字（价格、条数、概率）用等宽数字（`tabular-nums`）对齐，便于扫读。
- 信息密度以「能快速扫读」为准，不要为了留白把关键数字挤到首屏以外。

## 怎么验证

- 用 `zentrade-dev` 预览配置（端口 5175）打开受影响的页面，看页面快照与计算样式确认上面的点；具体步骤见 `verify` skill 第 4 道门禁。
- 本 skill 只做检查和修改工作区代码，不提交、**绝不 push**：push 到 `main` 会触发 GitHub Actions 部署到线上 VPS。
