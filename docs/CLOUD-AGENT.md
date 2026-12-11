# 云电脑上的个人 Agent 接入 Academic OS（#26）

适用场景：Academic OS 仍然在你自己的 Windows 电脑上，邮件、令牌和事项都只存在这台电脑里；个人 Agent 跑在云电脑或云主机上，比如阿里云无影云电脑或 AgentBay 上的 OpenClaw、腾讯云 Lighthouse 的 Hermes 模板、Hermes Cloud。

```
云电脑上的 Agent ──HTTPS(tailnet)──> 你电脑上的 tailscale serve :8443 ──> 127.0.0.1:8767 /mcp（代理网关）──> 业务 API
```

> **电脑会关机，又想让常开的云端 Agent（如 Meta Muse）直接盯着 Moodle？** 不经过 Academic OS 的只读脚本见 [MUSE.md](MUSE.md)。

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
8. 按接入包 README 的“预检与定时”一节放好预检脚本、建定时任务（见下文）。

## 预检：没有新内容时不唤醒模型

`scripts/agent/academic_os_wake.py`（接入包里的 `wake/academic_os_wake.py`）不绑定具体 Agent：只用 Python 标准库，Python 3.8+，Linux、macOS、Windows 都能跑。Agent 的调度器每隔几分钟运行它一次，它只调一次 MCP 工具，最后一行输出 `{"wakeAgent": true|false, "context": "..."}`，和 Hermes 版预检的格式相同。只有 `wakeAgent` 为 true 时才需要启动模型。

| 设置 | 来源（先找到的优先） |
|---|---|
| 地址、令牌 | 环境变量 `ACADEMIC_OS_MCP_URL`、`ACADEMIC_OS_TOKEN`，再到配置文件的 `url`、`token` |
| 配置文件 | `--config`，默认 `~/.academic-os-agent/config.json`（Windows 是 `%USERPROFILE%\.academic-os-agent\config.json`） |
| consumer | `--consumer`，再到配置文件的 `consumer`，默认 `agent` |
| 状态文件 | `--state`，默认 `~/.academic-os-agent/wake-<consumer>-<mode>.json` |

- `--mode mail`（默认）：有新采集的邮件、新的 Google 授权问题，或 Academic OS 不可达时唤醒。不可达和令牌失效每 6 小时最多提醒一次；同一批没确认的邮件 30 分钟才重试一次，坏掉的 Agent 不会每轮都烧 token。
- `--mode brief`：取 `morning_brief`，一天最多唤醒一次；没有学习块、72 小时内截止、待打卡、待核对邮件和健康问题时不唤醒。早报全文和昨天没打卡的块（含 `item_id`、`start`）放在 `context` 里。
- `--check`：调一次 `health`，打印连通结果和配置文件的权限命令，不唤醒。
- `--on-wake <命令>`（或配置文件的 `on_wake`）：给 cron、systemd、任务计划程序用，唤醒时运行这个命令，原因放在环境变量 `ACADEMIC_OS_WAKE_CONTEXT`。
- 令牌只放在 Authorization 头里，不会出现在任何输出、日志、状态文件里，也不会传给 `--on-wake` 的命令。地址必须是 https（只有 127.0.0.1 可以用 http）。
- 配置文件只让自己能读：Linux/macOS `chmod 600 ~/.academic-os-agent/config.json`（权限过宽时脚本会在 stderr 提醒）；Windows `icacls "%USERPROFILE%\.academic-os-agent\config.json" /inheritance:r /grant:r "%USERNAME%:F"`。

各 Agent 的定时写法由 `agent-kit --output` 生成在接入包 README 里：

| Agent / 系统 | 定时方式 |
|---|---|
| Hermes | `hermes cron create "every 2m" … --script academic_os_wake.py`（脚本放 `~/.hermes/scripts/`） |
| OpenClaw | `openclaw automations add --every 2m --trigger-script openclaw-trigger.js …`，接入包附带 trigger 脚本 |
| Linux | crontab 或 systemd 用户级 timer，配合 `on_wake` |
| Windows | `schtasks /Create … /SC MINUTE /MO 2`，配合 `on_wake` |

旧的 `scripts/hermes/academic_os_wake.py` 保持原样，已有的 Hermes 部署不用改；新部署两个都能用，见 [HERMES-REMOTE.md](HERMES-REMOTE.md)。

## 早报和打卡

1. 每天 08:30，Agent 调 `morning_brief`（或由 `--mode brief` 预检带来），把 `text` 原样发给你。
2. `missed_checkins` 是昨天排了、还没打卡的学习块。Agent 逐个问你做完没有。
3. 你回答以后，Agent **按你的原话**对每一块调用 `study_block_checkin(item_id, start, done)`。你没回答的块不记，Agent 不能替你猜。
4. 打卡要写入，令牌需要 `draft` 范围（生成接入包时加 `--write`）。只读令牌下 Agent 只提醒、不记录，你可以在工作台自己打卡。

## 经 Agent 自己的 IM 渠道推送

推送渠道用 Agent 自己接好的，不经过 Academic OS。下面是 OpenClaw 的写法（2026-12 按 OpenClaw 文档 automation/cron-jobs 核对）：

```bash
# 飞书：先 openclaw plugins install @openclaw/feishu 并在 OpenClaw 里接好飞书机器人
openclaw automations add --name academic-os-mail --every 2m \
  --trigger-script ~/.academic-os-agent/openclaw-trigger.js --session isolated \
  --message '<接入包 README 里的邮件提示词>' --announce --channel feishu --to "<飞书会话 ID>"

# QQ：openclaw plugins install @tencent-connect/openclaw-qqbot
openclaw automations add --name academic-os-brief --cron "30 8 * * *" --tz Asia/Shanghai --session isolated \
  --message '<接入包 README 里的早报提示词>' --announce --channel qqbot --to "<QQ 会话 ID>"
```

- 已核实：`automations add`（旧名 `openclaw cron`）的 `--every`、`--cron`、`--tz`、`--session isolated`、`--message`、`--announce --channel --to`、`--trigger-script`；trigger 脚本里的 `exec({ command })` 和返回值 `{ fire, message, state }`，`fire: false` 不启动模型，`message` 会追加到这一轮消息里；飞书插件 `@openclaw/feishu`，QQ 插件 `@tencent-connect/openclaw-qqbot`（配置在 `channels.qqbot`）；静默回复是 `NO_REPLY`；旧的 heartbeat 配置已改成普通定时任务。
- **未核实**：飞书和 QQ 的 `--channel` 取值、`--to` 的格式（以你的 OpenClaw 里显示的会话 ID 为准）；钉钉没有 OpenClaw 官方插件，社区插件的写法未核实；`--cron` 能否和 `--trigger-script` 一起用；Windows 上 trigger 脚本的 `exec()` 用哪个 shell；更早版本的 OpenClaw 是否有 `--trigger-script`。
- Hermes 用 `--deliver <渠道>`，写法见 HERMES-REMOTE.md 第 5 步。其它 Agent 用 `on_wake` 调它自己的发消息命令。

Agent 读邮件时用自己的 consumer 名（默认就是 Agent 名，比如 `mail_feed(consumer="openclaw")`）。`health.consumers` 会显示它的心跳，KPI 的 R3 推送延迟会用它（有 `hermes` 时优先 `hermes`），报告里写明是哪一个。

## 15 分钟接入检查清单

- [ ] 你的电脑：`agent_gateway_port: 8767` 已打开，本机 `curl.exe -s -o NUL -w "%{http_code}" -X POST http://127.0.0.1:8767/mcp` 返回 401。
- [ ] `tailscale serve status` 只有 `:8443 → 127.0.0.1:8767`，没有 Funnel 标记。
- [ ] `agent-kit --agent <名字> --url … --output <新目录>` 生成了接入包，里面有 `wake/academic_os_wake.py`。
- [ ] 令牌已签发（要打卡就用 `--write` 的范围），只出现在云电脑的环境变量或 `config.json` 里，没有进聊天、截图或 Git。
- [ ] 云电脑上 `tailscale ping <你的电脑>` 通。
- [ ] 配置片段已合并、MCP 已重载，Agent 能调通 `health`。
- [ ] `config.json` 权限已收紧（chmod 600 或 icacls），`python3 ~/.academic-os-agent/academic_os_wake.py --check` 打印 ok。
- [ ] 手动跑一次预检，最后一行是 `{"wakeAgent": ...}`；再跑一次 `--mode brief`。
- [ ] 两个定时任务已建好（邮件每 2 分钟一次，早报 08:30 一次），推送到你常用的 IM。
- [ ] 第二天早上收到早报；工作台 `health.consumers` 里能看到这个 Agent 的心跳。

## 撤销

你的电脑上：退出 Academic OS，执行接入包 README 里的 `token-revoke --name …`，正在用这个令牌的 Agent 30 秒内失去访问。不再用云端 Agent 时，再执行 `tailscale serve --https=8443 off`。
