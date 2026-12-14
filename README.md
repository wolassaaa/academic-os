# Academic OS

**Academic OS is a self-hosted study assistant for Windows.** It reads Moodle and, optionally, a Gmail mailbox, turns deadlines into a to-do board, splits the work into study blocks around your calendar, and gives you a short morning brief. Everything runs on your own PC. By default your mail and tokens never leave it; if you connect a cloud agent, that agent can read the brief, the digests and mail excerpts. You connect Google with your own Google Cloud OAuth client, so you are the only user of your copy.

## 现在的状态（2026-12-15）

- **还没有正式发布。** Releases 里只有 `v1.0.0-rc1` 草稿，没有可下载的发布包；现在只能[从源码运行](docs/DEVELOPER.md)。
- **还没有经过真实使用的检验。** 截至 2026-12-15 还没有真实使用数据，作者本人也还没用它度过一个学期；下学期开学后先自用 14 天再决定去留，规则见 [ROADMAP](docs/ROADMAP.md)。
- **只想要 Moodle 截止提醒？** 不需要这整套。一个只用标准库的脚本就够：[`scripts/agent/moodle_watch.py`](docs/MUSE.md)，带 72/24/3 小时提醒、改期重提醒、已交停发，可以交给 Hermes、OpenClaw、Muse 或普通 cron 在云端跑，电脑关机也不影响。
- **学校邮箱在 Microsoft 365？**（例如浸大学生邮箱 `@life.hkbu.edu.hk`）本程序读不了 Outlook/Exchange，只能读转发到个人 Gmail 的副本；学校是否允许自动转发，要自己确认。

![本周看板（演示数据）](docs/images/board-home.png)

<sub>截图里的课程、邮件和账号都是虚构的演示数据，生成方法见 [演示数据](docs/DEMO.md)。</sub>

## 30 秒看懂

学期里，作业截止散落在 Moodle、老师的邮件和课程群里，很容易漏掉一个。Academic OS 每隔几分钟把它们收到一起：

1. **收集**：读 Moodle 的作业、测验和提交状态；可选读学校 Gmail。
2. **核对**：邮件里像截止日期的内容先进“待核对”，你点一下确认才成为正式待办，不会自动把垃圾通知变成任务。
3. **排程**：按截止时间和预估工时，把大作业拆成几个学习块，避开日历上已有的安排。
4. **提醒**：每天早上一份早报（今天的学习块、72 小时内截止、待核对邮件），在“现在”页和 MCP 里提供。程序本身在默认的影子模式下不推送任何提醒；要推送到手机，交给你自己的 Agent。

| 邮件候选：确认后才变成待办 | 全部待办：截止和安排一目了然 |
|---|---|
| ![邮件候选核对](docs/images/board-mail-candidate.png) | ![全部待办与排程状态](docs/images/board-schedule.png) |

| 一项作业拆成几个学习块 | “现在”页：今天该关注什么 |
|---|---|
| ![任务详情里的学习块](docs/images/board-study-blocks.png) | ![现在页](docs/images/now-page.png) |

## 从源码运行 → 首次连接

> 目前没有可下载的发布包，只能从源码运行。只支持 Windows 10/11 x64，需要 Python 3.11+。

**1. 安装并启动**（详见 [开发者说明](docs/DEVELOPER.md)）

```powershell
./scripts/setup.ps1
.venv/Scripts/python.exe -m academic_os.cli --config config.json init --username owner
./scripts/run.ps1
```

在浏览器打开本机工作台：默认 `http://127.0.0.1:8765`，端口以 `config.json` 里的 `port` 为准（用桌面启动器时，以小窗口显示的地址为准）。`init` 时设置至少 8 位的密码。

**2. 连接 Moodle**

在工作台“账号与同步”里点“学校网页登录”，在浏览器里完成学校登录。学校网址默认是 HKBU，可以改成你学校的 Moodle。详细说明见 [账号连接](docs/CONNECTIONS.md)。

**3.（可选）连接邮箱**

- **只想收邮件**：用 IMAP + 应用专用密码读个人 Gmail（学校邮箱自动转发过去），不需要 Google Cloud 项目，见 [IMAP 收信](docs/IMAP.md)。
- **还要读写 Google 日历**：用你自己的 OAuth 客户端，大约 15 分钟，全程免费。按 [自建 Google OAuth 客户端指南](docs/GOOGLE-AUTH-RELEASE.md) 建好桌面客户端并下载 JSON，在“Google 账号与日历”的提示条里选择这个 JSON 上传，再点“登录 Google 账号”和“检查连接 / 选择日历”。

> 程序默认是 **shadow（影子）模式**：真实读取邮件和 Moodle，但写日历、发通知只生成预览，不会真的执行。确认一切正常后，再按 [运维文档](docs/OPERATIONS.md) 切到 live。

## 不连账号先试试

想先看看效果，或者录屏、截图，可以用演示数据起一个独立的实例，里面的课程、邮件和学习块全是虚构的，也不会碰到你的真实数据：

```powershell
.venv/Scripts/python.exe -m academic_os.cli demo --output demo --password demo-password-1
.venv/Scripts/python.exe -m academic_os.cli --config demo\config.json run
```

然后打开 `http://127.0.0.1:8775/board/`，用 `demo` / 你设的密码登录。端口、登录方式和已知缺口见 [演示数据](docs/DEMO.md)。

## 在手机和 iPad 上看

电脑上的 Academic OS 保持运行，手机和 iPad 通过 Tailscale 打开“现在”页：今天的学习块、马上要截止的事和待核对邮件，可以加到主屏幕。前提是在 `config.json` 里把 `remote_access` 设为 `full`，并用 `tailscale serve`（只在你的 tailnet 内）开放远程端；默认的 `dashboard` 模式下“现在”页看不到数据。账号管理不会开放到远程。

设置步骤见 [手机和 iPad：“现在”页](docs/NOW-PAGE.md)，远程访问的安全边界见 [部署文档](docs/DEPLOYMENT.md#tailscale-https-远程看板)。

## 接入云端 Agent

如果你在云电脑或云主机上跑个人 Agent（Hermes、OpenClaw 或任何支持 Streamable HTTP 的 MCP 客户端），可以让它通过 tailnet 读取早报、周摘要和邮件流，再用它自己的渠道推送。这样做以后，早报、周摘要和邮件摘录会到 Agent 那边。令牌按权限范围签发，不能确认草稿或发通知，`agent-kit` 生成的接入包默认只读，随时可以撤销。见 [云电脑 Agent 接入](docs/CLOUD-AGENT.md)。

## 已知限制

- **只支持 Windows**（10/11 x64）。凭据存在 Windows 凭据管理器。可选的 Windows 服务只能从源码安装，没有验收过。电脑关机、睡眠时不读取也不提醒。
- **只读 Gmail。** Outlook / Microsoft 365 学校邮箱需要先转发到 Gmail。
- **会看到 Google 的“未验证应用”提示。** Gmail 读取用的是 Google 的受限权限，这个项目没有、也不打算为公开分发去做 Google 验证。指南推荐 Personal 模式（按 Google 的说明，只有你自己的账号能授权，不弹警告，也没有 7 天过期），但这条路线**作者没有实测过**；选 Personal 后还要先停止程序，把 `config.json` 的 `google_oauth_publishing` 改成 `"production"`，否则会误报 7 天过期。External 模式会出现警告页，Testing 状态下授权 7 天就过期。
- **数据默认只存在本机。** 邮件、作业和日历映射在本机 SQLite，令牌在 Windows 凭据管理器。没有云端同步，换电脑要按 [运维文档](docs/OPERATIONS.md) 备份迁移并重新授权。
- 不调用任何模型，分类和提取都是确定性规则。
- Moodle 依赖学校开放官方移动应用服务；学校关掉的话，网页登录也绕不过去。

## 数据与隐私

后台只监听 `127.0.0.1`。远程访问需要你自己配置 Tailscale，并且默认只读。程序不保存学校密码，自己不会把你的邮件发给任何第三方；你接入的云端 Agent 能读到早报、周摘要和邮件摘录。断开 Google 账号会停止后续同步，但不等于在 Google 那边撤销授权，彻底撤销请到 Google 账号的“第三方应用和服务”页面。

## 开发与运维

- [开发者说明](docs/DEVELOPER.md)：从源码安装、CLI 命令、测试、打包和文档索引
- [便携版说明](docs/PORTABLE.md)：构建、升级与回滚 · [迭代路线](docs/ROADMAP.md)
- [部署与 HTTPS 网关](docs/DEPLOYMENT.md) · [备份、恢复与迁移](docs/OPERATIONS.md)

## 写在前面 (｡･ω･｡)ﾉ

这是我第一个正儿八经、想认真做下去的项目。初衷很简单：把分散的邮件、作业和截止时间整理好，少一点手忙脚乱。还在边用边改，欢迎提 Issue、反馈体验或提交 PR。提 Issue 时请不要贴真实邮件、课程截图或任何令牌。

👉 [项目声明：第一次认真做项目，请多关照](docs/PROJECT-STATEMENT.md)

MIT 许可，第三方组件见 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)。
