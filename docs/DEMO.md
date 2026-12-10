# 演示数据

录屏、截图和宣传视频只能用演示数据，不能出现真实邮件、课程或账号。`demo` 命令（便携版和源码都有）生成一个独立的演示实例：新的配置文件和新的数据库，课程、邮件、人名和地址全是虚构的。脚本不读 Gmail、Moodle、日历，也不读凭据管理器里的值。

## 生成和启动

便携版（只下载了 ZIP，不需要 Python）：

```powershell
.\AcademicOS.exe --cli demo --output demo --password demo-password-1
.\AcademicOS.exe --cli --config demo\config.json run
```

源码：

```powershell
./scripts/setup.ps1
.venv/Scripts/python.exe -m academic_os.cli demo --output demo
.venv/Scripts/python.exe -m academic_os.cli --config demo/config.json run
```

`scripts/demo-data.py --output demo` 仍然可用，做的是同一件事。

- 输出目录必须是**还不存在**的目录，脚本不会复用或覆盖已有数据。
- 默认端口 8775/8776，可以和真实实例（8765/8766）同时运行。用 `--port` 改。
- 登录名 `demo`，密码随机生成并只打印一次；录屏时可以用 `--password` 指定一个。
- 学习块和截止时间相对于生成时刻计算。隔天录屏请重新生成，早报里的“今天的学习块”才对得上。

## 里面有什么

| 内容 | 演示数据 |
|---|---|
| 课程 | DEMO 1010 数据结构、DEMO 2020 学术英语写作、DEMO 3030 线性代数（都标了“虚构课程”） |
| 正式事项 | 5 个未完成（作业、小测、期中考试、阅读报告）+ 1 个已完成 |
| 邮件 | 3 封，发件人 `course-office@school.example`（RFC 2606 保留域名），正文注明“演示邮件” |
| 邮件候选 | 2 条待核对：Lab 3 截止、写作工作坊报名 |
| 学习块 | 用排程器 v2 生成草稿并确认，约 12 个学习块 |
| 账号 | 没有 Google、Moodle、飞书连接；shadow 模式，不会写任何外部日历 |

## 主流程核对（2026-12-05）

用演示实例在浏览器里走了一遍（1440×900 和 390×844）：

| 步骤 | 入口 | 结果 |
|---|---|---|
| 早报 | `GET /api/v1/brief/morning`、MCP `morning_brief` | ✅ 列出今天的学习块、72 小时内截止、待核对邮件 2 封。界面上用“现在”页（`/board/now.html`）展示 |
| 作业 | 看板“本周”“全部待办”、任务详情 | ✅ 6 个正式事项，按课程着色，显示截止和“已安排” |
| 排好的学习块 | 任务详情“学习块”、卡片和全部待办“已安排 N 块” | ✅（12/11 起）任务详情列出全部学习块，已过的变淡，下一块加框；卡片写“已安排 N 块 · 下一块 …” |
| 邮件候选确认 | 邮件简报 → 邮件详情 →“确认为待办” | ✅ 确认后正式事项从 6 个变为 7 个，候选原文和截止证据都在 |

截图在 `docs/images/`：`board-home.png`（本周）、`board-schedule.png`（全部待办与排程状态）、`board-mail-candidate.png`（邮件候选核对）、`board-mobile.png`（手机宽度）。都只含上面的虚构数据。

## 已知缺口

12/11 更新：原来的 1（早报没有界面）由“现在”页解决；2（看板只显示第一个学习块）、3（任务详情多出一行 `null`）、4（便携包不能生成演示数据）已修复；6（`interactions.css` 404）已不再出现。还剩：

1. **演示实例共享本机凭据管理器。** 凭据库按 Windows 用户区分，不按数据目录区分。如果这台电脑上已经上传过 Google 客户端，演示实例的“登录 Google 账号”按钮会直接可用。录屏时不要点它。
