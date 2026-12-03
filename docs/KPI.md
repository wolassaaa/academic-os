# KPI 周报

v1.0 圣诞版的 KPI 定义和每周读数在 GitHub Issue #11。这份报告从本机数据里把能算的 KPI 算出来，**只读，不修改任何数据**。

## 怎么读

服务在运行时（B 机常驻），用 API 或 MCP：

- HTTP：`GET /api/v1/kpi?days=7`，需要 `read` 权限的令牌。
- MCP：`kpi_report(days=7)`。Hermes 可以每周日晚上调一次，把结果发给你。

服务停止时，也可以用命令行（命令行会占用实例锁，所以运行中不能用）：

```powershell
AcademicOS.exe --cli --config config.json kpi --markdown
AcademicOS.exe --cli --config config.json kpi --save   # 另存 data/exports/kpi-YYYY-Www.md
```

`--days` 可选 1–31，默认 7。

## 现在能算的

| KPI | 来源 |
|---|---|
| R2 Moodle 覆盖率 | 每次 Moodle 同步后的对账（`GET /api/v1/moodle/reconciliation`、MCP `moodle_reconciliation`）：快照里列出的活动中，Academic OS 有多少。这是采集器自检：Moodle 不返回给这个令牌的活动查不到，所以仍要手动抽几门课到 Moodle 网站核对。 |
| R3 推送延迟 p95 | `health.latency`：采集 → Hermes 确认。要得到“邮件到达 → 推送”，再加上 `collection_p95_seconds`。 |
| R4 邮件候选精确率 | 窗口内的 确认 ÷（确认 + 忽略）。 |
| R5 排程覆盖率 | 未来 7 天截止的未完成正式事项中，已排时段的比例；没排上的，用排程器空跑一次给出原因（`missing_estimate`、`insufficient_time`、`needs_review`、`fits_but_not_scheduled`）。 |
| H1 需重新授权 | 窗口内授权失效告警次数（每次故障算一次，不按通知渠道重复计）。 |
| H4 Hermes 心跳 | 窗口内 stale / stuck 告警次数和当前状态。 |
| H5 重复日历事件 | 同一事项在同一日历上有多个事件的数量。 |
| H6 过期来源 | 当前超过新鲜度阈值没有成功同步的来源。 |

## 暂时算不了的

报告里标为 `not_measured` 并写明原因，**不会当成 0 或达标**：

- R7 学习块完成率：窗口内已经结束的学习块里，打卡“完成”或所属事项已完成/已提交的比例，目标 60%。没打卡的算未完成，单独列出数量。窗口内没有学习块结束时为 `not_measured`。
- R6、H2、H3 在这个版本上线前没有历史，新装或刚升级时也会先显示 `not_measured`，跑满一周后才是完整一周的数字。

## 历史记录（第 1 周起）

| 指标 | 记录方式 | 计算 |
|---|---|---|
| R1 漏截止 | 不需要新记录，直接看事项 | 窗口内截止时间已过、仍未完成也未在学校提交的正式事项，列为**候选**。线下交了但没标记的也会出现，需要你逐条确认。目标 0。 |
| R6 每日使用 | `usage_days`：登录后的看板每天第一次请求记一笔（按配置时区算日期）；Hermes 令牌访问另记为 `agent`，不计入 | 有看板使用的天数，目标每周 6 天。开着自动刷新的看板标签页也算。 |
| H2 可用率 | `uptime_minutes`：worker 每 10 秒心跳一次，每分钟记一行 | 有心跳的分钟数 ÷ 窗口分钟数（从窗口内第一次心跳算起）。目标 99%。 |
| H3 同步成功率 | `source_runs`：每次来源同步（Moodle、Gmail、日历等）记一行成功或失败 | 成功次数 ÷ 总次数，同时按来源分开列。目标 95%。 |

三张表只保留 40 天。看板使用记录写入失败不会让请求失败；同步和心跳记录跟原来的状态写在同一个事务里。

## 每周摘要（第 1 周起）

`GET /api/v1/digest/weekly` / MCP `weekly_digest`：未完成的正式事项按 已逾期 / 72 小时内 / 7 天内 分组，带剩余天数和 Moodle 提交状态（已交 / 进行中 / 未开始 / 未知），单独列出“缺交”（已逾期且未提交），并附最近一次 Moodle 对账摘要。Hermes 推送和早报都用它。
