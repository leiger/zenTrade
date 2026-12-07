---
title: Claude Code 工作流
type: reference
status: active
updated: 2026-12-07
owner: leiger
read_when: 想知道本仓库有哪些 Claude Code skills、各自什么时候用、自动化不能碰的红线，或在新机器上恢复这套工作流时
---

# Claude Code 工作流

## 仓库内置的 skills

位于 `.claude/skills/`，随 git 同步，clone 后 Claude Code 自动可用。

| Skill | 用途 | 什么时候用 |
| --- | --- | --- |
| `verify` | 验收流水线：前端 lint → 前端 build → 后端 pytest → 预览冒烟 → 文档 lint | 任何非平凡改动宣布完成前 |
| `ui-check` | 按根目录 `CLAUDE.md` 的视觉与编码规范检查 UI 改动 | 前端 UI 改动提交前 |
| `backtest` | 跑 `scripts/backtest-strategies.py`，读懂价格口径，把结论写成新的 journal | 重测策略、验证快照口径时 |
| `data-health` | 只读巡检：后端存活、数据源健康、快照连续性、计数对账、文档 lint | 想知道采集是否正常，或定时巡检 |

相关命令（根目录 `package.json`）：

```bash
npm run dev          # 同时起后端（8000）和前端（5175）
npm run test:api     # 后端 pytest
npm run docs:index   # 重新生成文档索引
npm run docs:lint    # 文档 lint
pnpm --dir zentrade-app lint
pnpm --dir zentrade-app build
```

## 预览配置

`.claude/launch.json` 已纳入版本库，`preview_start` 按名字启动：`zentrade-api`（8000）、`zentrade-dev`（5175）、
`zentrade-prod`（3100，autoPort，需先 build）。前端端口固定 5175，是有意为之，不要改。详见
[本地开发与线上数据](./local-dev.md)。

## 定时巡检（可选，每台电脑设置一次）

定时任务存在本机，不随 git 同步。需要时在 Claude Code 桌面版里说：

> 创建定时任务：每天上午 9 点在本仓库执行 data-health 项目 skill（.claude/skills/data-health/SKILL.md），严格按其中规程运行并产出报告。

定时任务只在桌面 app 打开时运行。`data-health` 是只读巡检，不需要任何 git 权限。

## 红线（所有自动化共同遵守）

- **绝不 `git push`，尤其是 `main`。** `.github/workflows/deploy.yml` 在 push 到 `main` 时触发：SSH 到线上 VPS，
  `git pull origin main` 后 `docker compose up -d --build`。push 就等于发布到生产，只能由用户本人做。
- 不提交、不切分支、不改 git 配置，除非用户在对话里明确要求。
- 验收门禁（`verify`）不过的代码不提交。
- 可以 SSH 到线上服务器做只读操作；任何改变线上状态的操作（重启 / 重建容器、改文件、删数据、`git pull`）先在对话里问用户。不读、不打印 `.env.production`。连接方式与行为规范见 [线上服务器](./production-server.md)。
- 回测与巡检只产出报告，不替用户做任何交易动作。
