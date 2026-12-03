# 云电脑上的个人 Agent 接入 Academic OS（#26）

适用场景：Academic OS 仍然在你自己的 Windows 电脑上，邮件、令牌和事项都只存在这台电脑里；个人 Agent 跑在云电脑或云主机上，比如阿里云无影云电脑或 AgentBay 上的 OpenClaw、腾讯云 Lighthouse 的 Hermes 模板、Hermes Cloud。

```
云电脑上的 Agent ──HTTPS(tailnet)──> 你电脑上的 tailscale serve :8443 ──> 127.0.0.1:8767 /mcp（代理网关）──> 业务 API
```

网关本身不区分是哪种 Agent：只认 Bearer 令牌，权限按令牌范围给，撤销 30 秒内生效。管理 API 不经过网关。

## 三种连法

| 方式 | 适合 | 说明 |
|---|---|---|
| **云电脑加入 tailnet（推荐）** | 能装 Tailscale 的云电脑（Windows 云电脑、Linux 云主机） | 在云电脑上安装 Tailscale 并登录同一个账号，地址就是 `https://<你的电脑>.<tailnet>.ts.net:8443/mcp`。不需要公网端口。 |
| 只读令牌 | 只用来提醒、摘要的 Agent | `token --scopes read`，Agent 只能读，不能排程、同步或确认任何东西。 |
| 公网暴露（不推荐） | 没法装 Tailscale 的托管 Agent | 需要 `tailscale funnel` 或其它隧道把网关放到公网。任何拿到令牌的人都能读你的学业数据和邮件摘要，而且网关只有令牌这一层保护。真要这样做，只发 `read` 令牌、定期轮换，并在不用时关掉隧道。 |

## 步骤（约 15 分钟）

**你的电脑（Academic OS 一侧）**

1. 按 [HERMES-REMOTE.md](HERMES-REMOTE.md) 的 A 机部分打开网关：`agent_gateway_port: 8767`，然后 `tailscale serve --bg --https=8443 http://127.0.0.1:8767`。
2. 生成接入包（不需要退出 Academic OS，不会碰到令牌）：

   ```powershell
   & 'C:/AcademicOS/AcademicOS.exe' --cli agent-kit --agent openclaw --url https://<你的电脑>.<tailnet>.ts.net:8443/mcp --output C:/AcademicOS/kit-openclaw
   ```

   `--agent` 可选 `hermes`、`openclaw` 或 `generic`（任何支持 Streamable HTTP 的 MCP 客户端）。默认只读；要让 Agent 生成排程草稿、触发同步，加 `--write`。确认草稿永远不交给 Agent。
3. 退出 Academic OS，按接入包 README 里的命令签发令牌（例如 `token --name openclaw-cloud --scopes read`），终端只打印一次。再启动 Academic OS。

**云电脑（Agent 一侧）**

4. 安装 Tailscale 并登录，确认能 `tailscale ping <你的电脑>`。
5. 把令牌放进环境变量 `ACADEMIC_OS_TOKEN`：Hermes 放 `~/.hermes/.env`；OpenClaw 放它的环境配置。不要写进聊天、截图或 Git。
6. 合并配置片段：
   - Hermes：`hermes-mcp.yaml` 合并进 `~/.hermes/config.yaml` 的 `mcp_servers`，然后 `/reload-mcp`。
   - OpenClaw：`openclaw-mcp.json` 合并进 OpenClaw 配置的 `mcp.servers`；`skills/academic-os/SKILL.md` 复制到 OpenClaw 的 skills 目录。
   - 其它客户端：`mcp.json` 的 `mcpServers` 段。
   如果重载后 `health` 返回 401，说明这个客户端没有展开 `${ACADEMIC_OS_TOKEN}`，改成令牌原文并收紧配置文件权限。
7. 用接入包 README 里的检查命令确认：不带令牌是 401，带令牌能调通 `health`。然后让 Agent 调一次 `weekly_digest`。

## 推送和统计

- Agent 读邮件时用自己的 consumer 名（默认就是 Agent 名，比如 `mail_feed(consumer="openclaw")`）。`health.consumers` 会显示它的心跳，KPI 的 R3 推送延迟会用它（有 `hermes` 时优先 `hermes`），报告里写明是哪一个。
- 推送渠道用 Agent 自己的：OpenClaw 接飞书 / QQ / 钉钉，Hermes 的 `--deliver`。定时任务写法见 HERMES-REMOTE.md 第 5 步，换成你的 Agent 的定时功能即可。

## 撤销

你的电脑上：退出 Academic OS，执行接入包 README 里的 `token-revoke --name …`，正在用这个令牌的 Agent 30 秒内失去访问。不再用云端 Agent 时，再执行 `tailscale serve --https=8443 off`。
