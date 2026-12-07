---
name: verify
description: zenTrade 验收流水线（前端 lint → 前端 build → 后端 pytest → 预览冒烟 → 文档 lint）。任何非平凡改动在宣布完成前使用；用户说「验证一下」「跑一遍检查」「确认能用」时使用。
---

# Verify — zenTrade 验收流水线

所有门禁按顺序通过，改动才算完成。任何一道失败：修代码，从失败的那一道重新开始。
不要在有门禁失败时报告成功，也不要让用户手动去检查。

## 门禁（按顺序）

1. **前端 lint** — `pnpm --dir zentrade-app lint`（即 `eslint`，eslint-config-next）→ 退出码 0，0 个 error。warning 只接受改动前就存在的。
2. **前端 build** — `pnpm --dir zentrade-app build`（`next build`，含 TypeScript 类型检查）→ 必须通过。这就是类型门禁，不必另跑 `tsc`。
   - 只改了后端或文档时，1、2 可以跳过，报告里写明原因。
3. **后端测试** — `npm run test:api`（在 `zentrade-backend/venv` 里跑 `pytest -q`）→ 全绿。
   - 改了后端逻辑但没有覆盖：先在 `zentrade-backend/tests/` 补测试再跑。
   - 测试不联网、不依赖真实库；必须在本地 Python 3.9 下能跑（线上是 3.13）。
   - 报 `No module named pytest`：`zentrade-backend/venv/bin/pip install -r zentrade-backend/requirements-dev.txt`。
   - 只改了前端或文档时可以跳过。
4. **预览冒烟** — 只在改动能在浏览器或接口上观察到时做（页面、路由、接口返回）。纯类型 / 工具 / 文档改动跳过。
   - 用 `preview_start` 启动 launch 配置：后端 `zentrade-api`（8000），前端 `zentrade-dev`（5175）。端口固定，不要改。
   - 后端改动：`curl http://127.0.0.1:8000/health` 返回 `{"status":"ok"}`，再请求受影响的接口确认返回形状。后端接口本身无鉴权，本地可直接调。
   - 前端改动：页面需要登录。本地库没有账号时先在 `/register` 注册一个本地测试账号（凭据自己生成，不要向用户索要真实密码，也不要在回复里复述）。
     到受影响的路由，检查控制台错误与失败的网络请求为空，用页面快照确认内容与结构。
5. **文档** — 只在改动涉及 `docs/`、`CLAUDE.md`、`AGENTS.md` 时：`npm run docs:lint` → 退出码 0。
   报索引过期就跑 `npm run docs:index` 并把重新生成的文件一起纳入改动。warning 不阻塞。

## UI 改动

改动涉及用户可见的 UI（组件、样式、文案）时，宣布完成前再过一遍 `ui-check` skill 的清单。

## 红线

- **绝不 `git push`。** 本仓库 push 到 `main` 会触发 GitHub Actions（`.github/workflows/deploy.yml`）SSH 到线上 VPS 拉代码并重建容器，等于直接发布到生产。
- 不提交、不切分支，除非用户在对话里明确要求；提交也只在本地，push 永远由用户自己做。
- 门禁不过的代码不要提交。

## 报告

逐道写结果（通过 / 失败 + 关键输出）。跳过的门禁写明哪一道、为什么（例如「纯后端改动，前端 lint/build 跳过」）。
