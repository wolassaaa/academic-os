# Academic OS

**Academic OS is a self-hosted study assistant for Windows.** It reads your school Gmail and Moodle, turns deadlines into a to-do board, splits the work into study blocks around your calendar, and gives you a short morning brief. Everything runs on your own PC; your mail and tokens never leave it. You connect Google with your own Google Cloud OAuth client, so you are the only user of your copy.

![本周看板（演示数据）](docs/images/board-home.png)

<sub>截图里的课程、邮件和账号都是虚构的演示数据，生成方法见 [演示数据](docs/DEMO.md)。</sub>

## 30 秒看懂

学期里，作业截止散落在 Moodle、老师的邮件和课程群里，很容易漏掉一个。Academic OS 每隔几分钟把它们收到一起：

1. **收集**：读 Moodle 的作业、测验和提交状态，读学校 Gmail。
2. **核对**：邮件里像截止日期的内容先进“待核对”，你点一下确认才成为正式待办，不会自动把垃圾通知变成任务。
3. **排程**：按截止时间和预估工时，把大作业拆成几个学习块，避开日历上已有的安排。
4. **提醒**：每天早上一份早报（今天的学习块、72 小时内截止、待核对邮件）；手机和 iPad 上有只读的“现在”页；也可以交给你自己的 Agent 推送。

| 邮件候选：确认后才变成待办 | 全部待办：截止和安排一目了然 |
|---|---|
| ![邮件候选核对](docs/images/board-mail-candidate.png) | ![全部待办与排程状态](docs/images/board-schedule.png) |

| 一项作业拆成几个学习块 | “现在”页：今天该关注什么 |
|---|---|
| ![任务详情里的学习块](docs/images/board-study-blocks.png) | ![现在页](docs/images/now-page.png) |

## 下载 → 首次连接（三步）

> 只支持 Windows 10/11 x64。不需要安装 Python。

**1. 下载并校验**

到 [Releases](https://github.com/wolassaaa/academic-os/releases) 下载 `AcademicOS-v1.0.0-win-x64.zip` 和同名的 `.sha256`，在 PowerShell 里核对：

```powershell
(Get-FileHash .\AcademicOS-v1.0.0-win-x64.zip -Algorithm SHA256).Hash
```

输出要和 `.sha256` 文件里的值一致。

**2. 解压并启动**

把**整个文件夹**解压到一个可写的位置（例如 `D:\Apps\AcademicOS`），双击 `AcademicOS.exe`。浏览器会打开本机工作台 `http://127.0.0.1:8765`，第一次设置用户名和至少 8 位的密码。`_internal` 文件夹要和 EXE 放在一起。

**3. 连接 Google（用你自己的 OAuth 客户端）**

Academic OS 不提供共享的 Google 登录。你需要在自己的 Google Cloud 项目里建一个“桌面应用”OAuth 客户端，大约 15 分钟，全程免费：

1. 按 [自建 Google OAuth 客户端指南](docs/GOOGLE-AUTH-RELEASE.md) 建项目、启用 Gmail API 和 Google Calendar API、建桌面客户端，下载客户端 JSON。
2. 在工作台“账号与同步 → Google 账号与日历”展开“高级维护：应用组件与网络”，选择这个 JSON 上传。
3. 点“登录 Google 账号”，在浏览器里授权。然后点“检查连接 / 选择日历”，选要读的日历。

**只想收邮件、不想建 Google Cloud 项目？** 可以改用 IMAP + 应用专用密码读个人 Gmail（学校邮箱自动转发过去），不需要 OAuth、没有未验证提示、也不会 7 天过期，见 [IMAP 收信](docs/IMAP.md)。这时日历写入仍要 OAuth；不写 Google 日历的话可以完全跳过第 3 步。

Moodle 在同一页的“学校网页登录”连接，学校网址可以改（默认是 HKBU）。详细说明见 [账号连接](docs/CONNECTIONS.md)。

> 程序默认是 **shadow（影子）模式**：真实读取邮件和 Moodle，但写日历、发通知只生成预览，不会真的执行。确认一切正常后，再按 [运维文档](docs/OPERATIONS.md) 切到 live。

## 不连账号先试试

想先看看效果，或者录屏、截图，可以用演示数据起一个独立的实例，里面的课程、邮件和学习块全是虚构的，也不会碰到你的真实数据：

```powershell
.\AcademicOS.exe --cli demo --output demo --password demo-password-1
.\AcademicOS.exe --cli --config demo\config.json run
```

然后打开 `http://127.0.0.1:8775/board/`，用 `demo` / 你设的密码登录。不需要 Python；从源码运行时把 `.\AcademicOS.exe --cli` 换成 `.venv/Scripts/python.exe -m academic_os.cli`。端口、登录方式和已知缺口见 [演示数据](docs/DEMO.md)。

## 在手机和 iPad 上看

电脑上的 Academic OS 保持运行，手机和 iPad 通过 Tailscale 的 HTTPS 地址打开“现在”页：今天的学习块、马上要截止的事和待核对邮件，可以加到主屏幕。默认只读，不开放账号管理。

设置步骤见 [手机和 iPad：“现在”页](docs/NOW-PAGE.md)，远程访问的安全边界见 [部署文档](docs/DEPLOYMENT.md#tailscale-https-远程看板)。

## 接入云端 Agent

如果你在云电脑或云主机上跑个人 Agent（Hermes、OpenClaw 或任何支持 Streamable HTTP 的 MCP 客户端），可以让它通过 tailnet 读取早报、周摘要和邮件流，再用它自己的渠道推送。令牌按权限范围签发，不能确认草稿或发通知，`agent-kit` 生成的接入包默认只读，随时可以撤销。见 [云电脑 Agent 接入](docs/CLOUD-AGENT.md)。

## 两个北极星指标

v1.0 用两个指标判断“它有没有真的帮上忙”，定义和每周读数在 [Issue #11](https://github.com/wolassaaa/academic-os/issues/11)：

- **R1 漏截止数 = 0**：因为系统没显示或没提醒而错过的 Moodle 截止。原计划在期末季连续 14 天实测；期末已经结束，现在用本学期的真实数据回放来测。
- **R3 邮件推送延迟 p95 ≤ 10 分钟**：一封邮件到达，到你的 Agent 确认收到并推送出来，95% 的情况在 10 分钟以内。

12/05 起，北极星的实测改为常驻电脑上线后连续 14 天：每天都打开“现在”页（R6），R3 达标，健康指标不破线。本机读数用 `kpi` 命令或 `GET /api/v1/kpi` 查看，算法见 [KPI 周报](docs/KPI.md)。v1.0 发布时这些结果指标还没有完整的真实读数，发布说明里如实标为“待测”。

## 已知限制

- **只支持 Windows**（10/11 x64）。凭据存在 Windows 凭据管理器，后台服务用 Windows SCM。
- **会看到 Google 的“未验证应用”提示。** Gmail 读取用的是 Google 的受限权限，这个项目没有、也不打算为公开分发去做 Google 验证。用自己的 OAuth 客户端时，推荐选 Personal 模式（只有你自己的账号能授权，不弹警告，也没有 7 天过期）；如果用 External 模式，会出现警告页，Testing 状态下授权 7 天就过期。指南里写了每种情况怎么处理。
- **数据只存在本机。** 邮件、作业和日历映射在本机 SQLite，令牌在 Windows 凭据管理器。没有云端同步，换电脑要按 [运维文档](docs/OPERATIONS.md) 备份迁移并重新授权。
- 模型分析在 v1.0 里是关闭的，分类和提取都是确定性规则。
- Moodle 依赖学校开放官方移动应用服务；学校关掉的话，网页登录也绕不过去。

## 数据与隐私

后台只监听 `127.0.0.1`。远程访问需要你自己配置 Tailscale，并且默认只读。程序不保存学校密码，不向任何第三方发送你的邮件。断开 Google 账号会停止后续同步，但不等于在 Google 那边撤销授权，彻底撤销请到 Google 账号的“第三方应用和服务”页面。

## 从源码运行、开发与运维

- [开发者说明](docs/DEVELOPER.md)：从源码安装、CLI 命令、测试、打包和文档索引
- [便携版说明](docs/PORTABLE.md)：构建、升级与回滚
- [v1.0 发布说明](docs/RELEASE-v1.0.md) · [迭代路线](docs/ROADMAP.md)
- [部署与 HTTPS 网关](docs/DEPLOYMENT.md) · [备份、恢复与迁移](docs/OPERATIONS.md)

## 写在前面 (｡･ω･｡)ﾉ

这是我第一个正儿八经、想认真做下去的项目。初衷很简单：把分散的邮件、作业和截止时间整理好，少一点手忙脚乱。还在边用边改，欢迎提 Issue、反馈体验或提交 PR。提 Issue 时请不要贴真实邮件、课程截图或任何令牌。

👉 [项目声明：第一次认真做项目，请多关照](docs/PROJECT-STATEMENT.md)

MIT 许可，第三方组件见 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)。
