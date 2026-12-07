---
title: 线上服务器：连接方式与操作规范
type: reference
status: active
updated: 2026-12-07
owner: leiger
read_when: 要 SSH 到线上服务器看日志、查容器状态、导出线上库，或想知道哪些线上操作可以直接做、哪些必须先问用户时
---

# 线上服务器：连接方式与操作规范

## 一、连接

| 项 | 值 |
| --- | --- |
| IP | `43.167.202.33` |
| 用户 | `root`（`ubuntu` 用户不认本机密钥） |
| 密钥 | 本机 `~/.ssh/id_ed25519`（公钥已在服务器 `root` 的 `authorized_keys` 里） |
| 主机名 / 系统 | `VM-0-5-opencloudos`，OpenCloudOS |
| 仓库目录 | `/root/zenTrade`（即 `~/zenTrade`，`.github/workflows/deploy.yml` 部署时 `cd` 到这里） |

```bash
ssh -o IdentitiesOnly=yes -i ~/.ssh/id_ed25519 root@43.167.202.33
```

自动化里执行单条命令时加 `-o BatchMode=yes -o ConnectTimeout=10`，连不上就直接失败，不会卡在密码提示上：

```bash
ssh -o BatchMode=yes -o ConnectTimeout=10 -o IdentitiesOnly=yes -i ~/.ssh/id_ed25519 \
  root@43.167.202.33 'cd ~/zenTrade && docker compose ps'
```

想省事可以在本机 `~/.ssh/config` 里加一个别名（不随 git 同步，每台电脑配一次），之后 `ssh zentrade` 即可：

```
Host zentrade
  HostName 43.167.202.33
  User root
  IdentityFile ~/.ssh/id_ed25519
  IdentitiesOnly yes
```

新电脑要先把它自己的公钥追加到服务器 `/root/.ssh/authorized_keys`，私钥永远不离开本机。

## 二、服务器上有什么

`docker-compose.yml` 定义了四个服务，都在 `~/zenTrade` 下用 `docker compose` 管理：

| 服务 | 作用 |
| --- | --- |
| `backend` | FastAPI，库在命名卷 `db-data` 的 `/data/zentrade.db` |
| `frontend` | Next.js 生产构建，`API_URL=http://backend:8000` |
| `nginx` | 对外 80 / 443，配置来自仓库 `deploy/nginx.conf` |
| `certbot` | 证书 |

部署方式不变：push 到 `main` → GitHub Actions SSH 上来执行 `git pull origin main` + `docker compose --env-file .env.production up -d --build`。

## 三、操作规范

**可以直接做（只读，不改变线上状态）：**

- `docker compose ps`、`docker compose logs --tail=200 <服务>`、`docker stats --no-stream`
- `git -C ~/zenTrade log -5` / `status`，确认线上跑的是哪个提交
- `df -h`、`free -h`、`uptime` 等系统状态
- 在容器内只读查询 SQLite、`curl http://localhost:8000/health`
- 按 [本地开发与线上数据](./local-dev.md) 的方法用 SQLite 在线备份导出线上库并 `scp` 回本机（备份只读源库）

**必须先在对话里问用户、得到明确同意：**

- 重启、停止、重建容器（`restart` / `stop` / `up` / `down` / `build`）
- 在服务器上 `git pull`、切分支、改任何文件（含 `deploy/nginx.conf`）
- 删除文件、卷、镜像，或写入 / 修改线上数据库
- 安装软件、改系统配置、改 `authorized_keys`

**任何时候都不做：**

- 读取或打印 `.env.production`（里面是密钥）；需要确认某个变量是否存在时，只用 `grep -c '^VAR_NAME=' .env.production` 这类不输出值的命令
- 把线上导出的 `.db` 提交进仓库
