# 开发者说明

从源码运行、命令、检查和打包。目前没有公开的发布包，所有人都从源码运行；首次连接的顺序见 [README](../README.md)。

## 架构一句话

单机 Windows 学业工作台：SQLite 存任务、来源证据、排程草稿、日历同步、通知、审计和备份。一个进程管理本地工作台 `127.0.0.1:8765`、远程端 `127.0.0.1:8766` 和唯一 Worker；Agent 网关端口默认关闭（`agent_gateway_port=0`）。默认 shadow 模式，模型分析固定禁用。这些默认值和限制由 `Settings`（`src/academic_os/config.py`）校验，并由 `tests/test_repo_rules.py` 锁定。

技术栈：Python 3.11、FastAPI、SQLite、原生 JS 看板（无构建步骤、无 CDN），Windows 便携版用 PyInstaller 打包。

## 从源码运行

```powershell
./scripts/setup.ps1 -Development
.venv/Scripts/python.exe -m academic_os.cli --config config.json init --username owner
./scripts/run.ps1
```

打开 [本地工作台](http://127.0.0.1:8765) 并登录。初始化密码交互输入，至少 8 个字符。安装以 `requirements.lock.txt` 为版本约束。

Google 授权、Windows 服务的真实安装与重启、第二台电脑和公网访问只能在目标环境验收，离线测试不能替代。

## 检查

要跑的命令见仓库根目录的 [AGENTS.md](../AGENTS.md)，CI（`.github/workflows/ci.yml`）每次推送在 Windows 上跑同一套，另在 Ubuntu + Python 3.11 上只跑 `tests/test_moodle_watch.py`（脚本只用标准库）。工作台已冻结，Playwright 浏览器回归改成每周一次和手动触发（`workflow_dispatch`）。测试通过 `tests/conftest.py` 使用内存 keyring，子进程一碰 keyring 就报错，不会读写真实的 Windows 凭据管理器。浏览器回归脚本是独立运行的，不经过 conftest，所以它们建工作台时都传入内存凭据（`tests/test_keyring_isolation.py` 检查这一点）。以前写在文档里的规则（只绑 127.0.0.1、模型禁用、令牌默认权限、看板不用 CDN、vendor 哈希、换行符等）现在都是 `tests/test_repo_rules.py` 里的测试。

## 常用 CLI

每个命令的参数以 `python -m academic_os.cli <命令> --help` 为准。

| 命令 | 作用 |
|---|---|
| `init` / `run` / `check` | 新建配置和 owner；前台运行；数据库完整性和运行模式检查 |
| `reset-password` | 本机重置密码，撤销所有浏览器会话 |
| `token` / `token-revoke` | 签发、撤销 Agent Bearer 令牌（默认权限 read、draft、sync，不含 confirm 和 notify） |
| `agent-kit` | 生成云端 Agent 接入包，默认只读，见 [CLOUD-AGENT](CLOUD-AGENT.md) |
| `secret <名字>` | 把凭据隐藏输入写进 Windows 凭据管理器 |
| `backup` / `restore` | 停机备份与恢复，见 [运维文档](OPERATIONS.md) |
| `import-legacy` | 一次性导入旧版数据 |
| `kpi` | 只读 KPI 周报（已冻结），见 [KPI](KPI.md) |
| `shadow` / `cutover` | 影子模式与切换到 live |
| `package <zip>` | 打白名单源码包 |

便携版用 `AcademicOS.exe --cli ...` 调用同一套命令。

## 打包

- 源码包：`./scripts/package.ps1`
- Windows 便携版：`./scripts/build-portable.ps1 -SelfHosted`，见 [便携版说明](PORTABLE.md)
- 演示实例：`scripts/demo-data.py`，见 [演示数据](DEMO.md)

复用来源与许可见 [THIRD-PARTY-NOTICES.md](../THIRD-PARTY-NOTICES.md) 和 `src/academic_os/vendor/provenance.json`。

## 用户文档

- 连接：[账号连接](CONNECTIONS.md) · [自建 Google OAuth 客户端](GOOGLE-AUTH-RELEASE.md)
- 使用：[手机和 iPad：“现在”页](NOW-PAGE.md) · [KPI 周报（冻结）](KPI.md) · [演示数据](DEMO.md)
- Agent：[只盯 Moodle 的脚本](MUSE.md) · [云电脑 Agent](CLOUD-AGENT.md) · [Hermes 接入](HERMES.md) · [Hermes 远程](HERMES-REMOTE.md)
- 部署与运维：[部署与 HTTPS 网关](DEPLOYMENT.md) · [备份、恢复与迁移](OPERATIONS.md) · [便携版](PORTABLE.md)
- 发布（暂停）：[v1.0 发布说明草稿](RELEASE-v1.0.md) · [升级/回滚演练](DRILL-v1.0.md) · [路线](ROADMAP.md)

设计过程中的规格、迭代记录、验收台账和计划已从仓库删除（git 历史里仍可查），原因和实验数据见 PR 说明。
