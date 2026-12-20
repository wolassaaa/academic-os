# v1.0 便携包构建与升级/回滚演练记录（#6）

> **已暂停（2026-12-15）**：v1.0 发布暂停，本文只作存档，见 [ROADMAP](ROADMAP.md)。

日期：2026-12-05。机器：维护者的 Windows 11 Pro x64 开发机，Python 3.11.9，PyInstaller 6.22.3。只用虚构测试数据，没有碰任何真实数据目录。这是 **12/21 冻结前的预演**：正式 Release 要在冻结后的 main 上重新构建，SHA256 会不同。

## 1. 构建

| 项目 | 新版（v1.0 预演） | 旧版（v0.10） |
|---|---|---|
| 源码 | `origin/main` f3bec37 + 本 PR 的 `build-portable.ps1 -SelfHosted` | tag `v0.10`（bcda908），构建脚本换成本 PR 的版本以便跳过 OAuth 客户端导出 |
| 命令 | `./scripts/build-portable.ps1 -SelfHosted -OutputRoot dist/portable-v1` | 同左，`-OutputRoot dist/portable-v010` |
| 结果 | 成功 | 成功 |
| 耗时 | 52 秒（含 PyInstaller 和许可证复制） | 46 秒 |
| 文件夹 | 1,790 个文件，48,784,423 字节（约 47 MB） | 约 50 MB |
| ZIP | `Compress-Archive` 5.4 秒，26,451,915 字节（约 25 MB） | 未打 ZIP |
| SHA256 | `36EE6AD7ECF117C8E8DF6FCD941312A2860971576523F3FBA5FE62EC6E74EA32`（预演包，不发布） | — |
| OAuth 客户端 | 包内没有 `oauth-client.json` ✅ | 同左 |

构建日志只有两条无害警告（`pycparser.lextab`、`pycparser.yacctab` 隐藏导入找不到）。

`AcademicOS.exe --diagnose` 在自部署包上**失败**：`portable_check.py` 第 108 行断言包里一定有 OAuth 客户端。这是自部署方案和旧诊断假设的冲突，不影响正常启动。**12/06 已修复**：诊断改为识别自部署包，检查项 `self_hosted_no_bundled_client`；冻结后重建正式包时复跑。

## 2. 升级与回滚演练

测试数据：用 v0.10 源码生成的虚构数据目录（4 个手动事项含 1 个已完成、1 封虚构邮件和 1 条待核对候选，共 5 个事项）。演练在它的**复制**上进行。为了让强制结束进程后能马上再启动，演练配置把 `lease_seconds` 设为 30（见第 3 节）。

| # | 步骤 | 结果 |
|---|---|---|
| 1 | v0.10 `check` + `run`（升级前基线） | ✅ 完整性 ok，登录 200，5 个事项，看板 200；`/api/v1/kpi`、`/api/v1/brief/morning` 404（旧版没有） |
| 2 | v0.10 `backup <新目录>` + 整份复制 `data` 文件夹 | ✅ 0.8 秒，`manifest.json` 写出 |
| 3 | v1.0 `check` + `run` 同一数据目录 | ✅ 自动迁移，新增表 `source_runs`、`uptime_minutes`、`usage_days`；登录 200，5 个事项都在，KPI、早报、看板都 200；在新版里新建 1 个事项成功 |
| 4 | v1.0 没有自动生成升级前备份 | ⚠ v0.10 → v1.0 的迁移只加表，不触发 `before-*` 自动备份。**升级前必须手动备份** |
| 5 | 错误示范：只换回 v0.10 EXE，不动数据库 | ⚠ `check` 通过（exit 0），旧版能打开新库并忽略新表。这不是支持的回滚方式：旧版不维护新表，再升级时这些历史会断档 |
| 6 | 在已升级的目录上用 v0.10 `restore` 升级前备份 | ❌ `incompatible_backup_schema`。`restore` 要求当前库的每张表都在备份里，新版多出的 3 张表让它拒绝。v0.10 的 `restore` 已经发布，没法回头改 |
| 7 | **回滚方式 A**：v0.10 `restore` 到一个**新的空数据目录** | ✅ 1.7 秒，`sessions_invalidated: true`；启动后登录 200，事项与升级前完全一致 |
| 8 | **回滚方式 B**：停止新版 → 把 `data` 改名留档 → 复制回升级前的 `data` 快照 → v0.10 启动 | ✅ 表集合与升级前相同，事项一致；升级后在新版里新建的事项随回滚丢弃（预期） |
| 9 | 回滚后再次升级到 v1.0 | ✅ 再次迁移成功，登录 200，KPI、早报可用 |

每次启动到 HTTP 可用都在 0.8–1.7 秒之间。

## 3. 发现的问题

1. **原地 restore 回滚不可用（第 6 步）。** 用户文档改为：升级前停止程序，整份复制 `data` 文件夹和 `config.json`；回滚时用方式 B（换回文件夹），或方式 A（旧版 restore 到新目录）。已写进 [PORTABLE.md](PORTABLE.md#升级与回滚)。
2. **强制结束进程会留下 Worker 租约。** 第一次演练用强制结束停掉旧版，紧接着启动新版时，HTTP 端口先起来，随后日志报 `worker failed: RuntimeError`，进程退出。把演练配置的租约缩短到 30 秒并在每次强制结束后等它过期，就不再出现，所以判断是上一个进程的 Worker 租约还没到期（代码里对应 `Another Academic OS worker is already active`）。租约默认 1200 秒（[DEPLOYMENT.md](DEPLOYMENT.md) 已有说明）。正常使用请用启动窗口的“停止并退出”；如果进程被强制结束，等租约过期（默认 20 分钟）再启动。
3. **`--diagnose` 与自部署包冲突**（见第 1 节，12/06 已修复）。
4. 凭据管理器按 Windows 用户共享，不随数据目录回滚。演练没有用到任何凭据。

## 4. 还没做的（#6 其余项）

本次只覆盖便携包构建和复制数据上的升级/回滚。#6 里的 Google 发布与长期授权（超过 7 天）、Apple 改期读回、飞书消息回执、重启恢复和第二台 Windows 接管，需要真实账号和第二台电脑，仍待在目标环境验收。
