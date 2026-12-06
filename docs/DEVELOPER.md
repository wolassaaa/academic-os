# 开发者说明

这份文档收的是旧 README 里的技术内容：从源码运行、命令、测试、打包和各功能文档的索引。普通用户用便携版即可，见 [README](../README.md)。

## 架构一句话

单机 Windows 学业工作台：SQLite 持久化任务、来源证据、排程草稿、日历同步、通知、审计及备份。一个进程管理本地工作台 `127.0.0.1:8765`、远程只读端 `127.0.0.1:8766` 和唯一 Worker；可选的 Agent 网关 `127.0.0.1:8767`。初始为 **shadow** 模式；模型分析固定禁用。

技术栈：Python 3.11、FastAPI、SQLite、原生 JS 看板（无构建步骤、无 CDN），Windows 便携版用 PyInstaller 打包。

## 从源码运行

```powershell
./scripts/setup.ps1
.venv/Scripts/python.exe -m academic_os.cli --config config.json init --username owner
./scripts/run.ps1
```

打开 [本地工作台](http://127.0.0.1:8765) 并登录。初始化密码交互输入，至少 8 个字符。远程端需要 HTTPS 才能使用其安全会话 Cookie。工作台与远程端会话独立；远程端默认只提供登录、注销及精简看板，无法操作管理 API。

默认 setup 仅安装运行依赖；开发验证使用 `./scripts/setup.ps1 -Development`。安装使用本次验证的 `requirements.lock.txt` 作为版本约束。

源码包不含真实配置、数据库、Credential Manager 凭据或虚拟环境。新电脑需安装 Python 3.11+ 并重新执行 setup。Google/飞书授权、Windows 服务真实安装与重启、第二台电脑及公网 Funnel 验证需在目标环境完成；代码和离线测试不能替代这些验收。

## 测试与检查

```powershell
$env:PYTHONPATH = 'src'
.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider tests
.venv/Scripts/python.exe -m ruff check src tests
.venv/Scripts/python.exe scripts/check-publishable.py
.venv/Scripts/python.exe -m academic_os.cli --config config.json check
```

看板的浏览器检查（`tests/*_browser*.py`）用临时 SQLite 和真实 HTTP 服务跑 Playwright，需要单独安装浏览器。`scripts/check-publishable.py` 在提交前检查仓库里没有个人数据、邮箱或令牌。

## 常用 CLI

| 命令 | 作用 |
|---|---|
| `init` | 新建配置和 owner 账号 |
| `run` | 前台运行工作台、只读端和 Worker |
| `check` | 数据库完整性和运行模式检查 |
| `reset-password` | 本机重置密码，撤销所有浏览器会话 |
| `token` / `token-revoke` | 签发、撤销 Agent Bearer 令牌 |
| `secret <名字>` | 把凭据隐藏输入写进 Windows 凭据管理器 |
| `backup <目录>` / `restore <目录>` | 停机备份与恢复，见 [运维文档](OPERATIONS.md) |
| `kpi` | 只读 KPI 周报，见 [KPI](KPI.md) |
| `agent-kit` | 生成云端 Agent 接入包，见 [CLOUD-AGENT](CLOUD-AGENT.md) |
| `shadow` / `cutover` | 影子模式与切换到 live |
| `package <zip>` | 打白名单源码包 |

便携版用 `AcademicOS.exe --cli ...` 调用同一套命令。

## 打包

- 源码包：`./scripts/package.ps1`
- Windows 便携版：`./scripts/build-portable.ps1 -SelfHosted`，见 [便携版说明](PORTABLE.md)
- 演示实例：`scripts/demo-data.py`，见 [演示数据](DEMO.md)

复用来源与许可见 [THIRD-PARTY-NOTICES.md](../THIRD-PARTY-NOTICES.md)。

## 功能文档索引

**连接与来源**
- [账号连接](CONNECTIONS.md)：Google 登录、多账号、日历选择、Moodle 学校网页登录与旧授权接入。连接保存后立即生效。
- [自建 Google OAuth 客户端](GOOGLE-AUTH-RELEASE.md)
- [来源可靠性](BOARD-RELIABILITY.md) · [Moodle 登录诊断](MOODLE-LOGIN-DIAGNOSTICS.md)

**邮件**
- [迭代 2：邮件候选分流与逐条核对](ITERATION-2.md)。未确认候选保留原邮件和新邮件通知，不产生截止提醒；确认后成为正式邮件待办。
- [迭代 3：课程／作业／小组多标签、含原文摘录的邮件简报及增量消费](ITERATION-3.md)
- [邮件阅读](BOARD-MAIL-READ.md)：服务端分页、搜索与收件日期/核对筛选、全文、候选证据及事项双向跳转。
- [邮件核对](BOARD-MAIL-REVIEW.md) · [邮件查询性能](MAIL-QUERY-PERFORMANCE.md)

**看板**
- 服务启动后访问 `/board/`，或从旧工作台点击“新看板”。正式事项、时区、来源状态及本地事项完成已接服务。支持完成确认、版本冲突提示、断线同请求重试、原文证据及精确跳转旧工作台。
- [读取合同](BOARD-READONLY.md) · [完成闭环](BOARD-COMPLETION.md) · [个人重点](BOARD-FOCUS.md) · [历史与重新打开](HISTORY-AND-REOPEN.md)
- [手机和 iPad：“现在”页](NOW-PAGE.md)

**排程、早报与 KPI**
- [排程器](PLANNER.md)：学习块、截止缓冲、每日上限、考试复习
- [KPI 周报](KPI.md)：早报、周摘要和 KPI 的算法

**Agent**
- [Agent HTTP API 与 MCP](MCP.md) · [API](API.md) · [Hermes 接入](HERMES.md) · [Hermes 远程](HERMES-REMOTE.md) · [云电脑 Agent](CLOUD-AGENT.md)
- [禁用模型的预留协议](MODEL-CONTRACT.md) · [分类 AI 接口](CLASSIFICATION-AI-PORT.md)

**部署与运维**
- [部署、凭据及 HTTPS 网关](DEPLOYMENT.md)
- [备份、恢复、迁移与切换运行手册](OPERATIONS.md)
- [便携版](PORTABLE.md) · [主机迁移](HOST-MIGRATION-CODEX.md)

**规格与记录**
- [完整规格](Academic-OS-2.0-规格.md) · [验证记录与局限](IMPLEMENTATION-LEDGER.md) · [验收覆盖与待部署验证](ACCEPTANCE.md)
- [迭代路线](ROADMAP.md) · [导入前复核](PROJECT-REVIEW-20261013.md) · [轻量化实测与后续优先级](PERFORMANCE.md)
