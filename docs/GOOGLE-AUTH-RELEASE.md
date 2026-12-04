# 自建 Google OAuth 客户端

Academic OS v1.0 是“自己部署”的：每个人在自己的 Google Cloud 项目里建一个桌面 OAuth 客户端，自己是这个客户端唯一的用户。发布包里不带任何人的客户端，也不带令牌。

> **核对日期：2026-12-05。** 步骤按 Google 帮助中心当天的说明整理（来源列在文末）。没有在控制台里逐个按钮点一遍，Google 也会改界面文字；如果你看到的名称不一样，以控制台为准，欢迎提 Issue 更新。

为什么不提供一个共享的登录：程序读 Gmail 用的 `gmail.readonly` 是 Google 的受限权限。给陌生人共用一个客户端，要通过 Google 的应用验证，可能还要做安全评估；不验证的话，所有人加起来最多 100 个用户，而且每个人都会看到警告。各自建客户端没有这些问题。

## 先选方案

| | **A. Personal 模式（推荐）** | **B. External 模式** |
|---|---|---|
| 谁能授权 | 只有创建这个应用的那个 Google 账号 | 你添加的测试用户（最多 100 个），发布后任何账号 |
| 未验证提示 | 不出现 | 出现，点“继续”可以通过 |
| 7 天过期 | 没有 | Testing 状态下授权 7 天过期；发布为 In production 后没有这条限制 |
| 能否改 | 只能在新建应用时选，之后不能改成 External/Internal | 可以在 Testing 和 In production 之间切换 |
| 适合 | 只连**一个** Google 账号，并且能用这个账号登录 Google Cloud | 要连多个 Google 账号；或你的学校账号不能建 Cloud 项目 |

几个注意点：

- Personal 模式下，**用哪个账号建项目，就只能授权哪个账号**。同项目的其他 Owner/Editor 也授权不了，会报 `client_user_mismatch`。所以要用你打算读取邮件的那个账号去建。
- 学校账号如果属于 Google Workspace 组织，学校管理员可能禁止建 Cloud 项目，或限制 Gmail 这类受限权限。遇到这种情况只能找学校 IT，或者改用方案 B 并在个人账号的项目里把学校账号加为测试用户（前提是学校允许第三方应用访问）。
- 帮助中心没有写 Personal 模式对 Gmail 受限权限有没有额外限制。如果授权时被拒绝，请提 Issue 告诉我们，同时改用方案 B。

## 第 1 步：建项目

1. 打开 [Google Cloud 控制台](https://console.cloud.google.com/)，用你要连接的 Google 账号登录。第一次使用要同意服务条款。
2. 点顶部的项目选择器 →“新建项目”。名称随意，例如 `academic-os`。不需要结算账号，这几个 API 免费。
3. 确认顶部已切换到这个新项目。

## 第 2 步：启用 Gmail API 和 Google Calendar API

1. 左上角菜单 →“API 和服务”→“库”（API Library）。
2. 搜索 **Gmail API**，打开，点“启用”。
3. 回到库，搜索 **Google Calendar API**，打开，点“启用”。

## 第 3 步：设置 Google Auth Platform（原“OAuth 同意屏幕”）

1. 左上角菜单 →“API 和服务”→“OAuth 同意屏幕”，或直接搜索 “Google Auth Platform”。第一次进入会看到 **Get started**。
2. App Information：应用名称填 `Academic OS (self-hosted)` 之类，用户支持邮箱选你自己的邮箱。
3. Audience：
   - 方案 A：选 **Personal**。
   - 方案 B：选 **External**。（Internal 只适用于有 Cloud 组织的 Workspace 账号，并且只能授权同组织账号。）
4. Contact Information：填你自己的邮箱，用来接收 Google 的项目通知。
5. 同意 Google API 服务的用户数据政策，点“创建”。

方案 B 还要做：

6. 打开 **Audience** 页，在测试用户里加入你要连接的每一个 Google 账号。Testing 状态最多 100 个测试用户。
7. 发布状态（Publishing status）默认是 **Testing**，授权 7 天后过期，届时要在 Academic OS 里点“修复授权”重新登录。想避免每周重新登录，在 Audience 页点 **Publish app**，状态变成 **In production**。发布后：
   - 不再有 7 天过期；
   - 授权时会出现“Google 尚未验证此应用”的页面，点“高级”→“转至 …（不安全）”继续。这是给你自己用的应用，提示本身不影响功能；
   - 未验证应用的新用户总数有 100 人的上限，自己用不会碰到；
   - **发布前拿到的令牌不会自动延长**，发布后在 Academic OS 里对每个账号点一次“修复授权”。

Data Access 页面里可以不手动添加 scope，Academic OS 在授权时会请求下面这些权限，同意屏幕上会逐项列出：

| 权限 | 用途 |
|---|---|
| `gmail.readonly` | 读取邮件和原文依据（受限权限） |
| `gmail.send` | 可选的邮件提醒渠道，只发给你配置的收件人 |
| `calendar.calendarlist.readonly` | 列出你的日历，供你选择读哪些 |
| `calendar.events` | 读取日历占用；你确认排程后写入学习块 |

## 第 4 步：建桌面 OAuth 客户端

1. Google Auth Platform 左侧 →“Clients”→“Create client”。
2. 应用类型选 **Desktop app**（桌面应用），名称随意，点“创建”。桌面客户端不需要填重定向 URI：Academic OS 用 `http://127.0.0.1:<端口>` 回调，加 PKCE，这是 Google 对桌面应用推荐的方式。
3. 创建完成的对话框里**下载 JSON**。客户端密钥只在创建时完整显示一次，之后控制台只显示后四位。没下载到的话，在客户端详情里用“Add Secret”加一个新密钥再下载。
4. 下载的文件形如 `client_secret_xxx.apps.googleusercontent.com.json`，最外层是 `"installed"`。这个文件不要发给别人，不要传到 GitHub，也不要贴到 Issue 里。

## 第 5 步：填进 Academic OS

1. 启动 Academic OS，登录本机工作台 `http://127.0.0.1:8765`，进入“账号与同步”。
2. 在“Google 账号与日历”里展开 **高级维护：应用组件与网络**，在“Google 桌面客户端 JSON”处选择刚下载的文件。看到“Google 客户端已保存，可以登录账号”就好了。
   - 上传前页面可能显示“安装包缺少应用登录组件，请使用完整的新版安装包”。对自部署来说这条提示的意思是“还没上传客户端”，上传后就会消失，不需要换安装包。
3. 点 **登录 Google 账号**，在系统浏览器里选账号、同意权限，页面会自动回到工作台。
4. 点账号旁的 **检查连接 / 选择日历**，选要读取的日历，以及唯一一个用来写入学习块的日历（shadow 模式下只预览不写入）。
5. 告诉 Academic OS 你的发布状态，它据此估算授权什么时候过期、提前提醒：
   - 方案 A（Personal）或方案 B 已发布为 In production：先停止程序，在 `config.json` 里设置 `"google_oauth_publishing": "production"`，再启动。
   - 方案 B 仍是 Testing：保持默认值 `"testing"`，到期前两天健康页和 KPI 会提示“即将过期”。

客户端 ID 和密钥保存在 Windows 凭据管理器（service 名 `academic-os-v2`），不会写进 `config.json`、导出或备份。换电脑时要重新上传 JSON、重新登录。

## 常见问题

- **`redirect_uri_mismatch`**：客户端类型不是 Desktop app。重新建一个 Desktop app 客户端。
- **`access_denied` / “应用正在测试中”**：方案 B 下这个账号不在测试用户列表里。
- **`client_user_mismatch`**：方案 A 下用了不是创建者的账号授权。
- **一周后突然要重新登录**：方案 B 仍在 Testing。发布为 In production 后点“修复授权”。
- **撤销授权**：Academic OS 里“断开账号”只停止同步、保留历史；要在 Google 那边彻底撤销，到 Google 账号 → 安全 →“第三方应用和服务”里移除这个应用。也可以直接删除 Cloud 项目。

## 程序侧的授权行为

- 新账号用离线授权和 PKCE；正常同步用 refresh token 自动换 access token，不弹浏览器。
- 普通重连不强制 consent。Google 不返回新 refresh token 时，只有客户端一致、且授权码换来的身份与原账号一致时，才保留旧 refresh token。
- “修复授权”显式请求 consent，用于撤销授权、权限不足或没有有效离线令牌。网络失败不算授权失效，不删除凭证。
- 授权流程 10 分钟有效，绑定发起授权的本机后台会话，只能用一次。
- 连接保存后立即排队同步，不用重启。

## 发布包与构建

- v1.0 公开发布包用 `./scripts/build-portable.ps1 -SelfHosted` 构建，**不打包任何 OAuth 客户端**。
- 不加 `-SelfHosted` 时，构建脚本仍会从构建机的凭据管理器导出 `google-oauth-client` 并打进包里。这个模式只用于维护者自己的私有包，不能用于公开 Release：它会把维护者的客户端密钥随 ZIP 公开，而且陌生人用它登录会受维护者项目的测试用户和验证状态限制。
- 自部署包的已知问题：`AcademicOS.exe --diagnose` 仍要求包里带客户端，会在 `portable_check.py` 的断言处失败。见 [v1.0 发布说明](RELEASE-v1.0.md#已知限制)。

## 维护者记录（历史）

v1.0 之前曾计划由维护者发布一个共享客户端并申请 Google 验证，为此准备过应用首页、隐私政策草稿（`APPLICATION-HOMEPAGE-DRAFT.md`、`PRIVACY-POLICY-DRAFT.md`）和下面的权限说明。2026-10-12 核查时，维护者项目处于 External / Testing，“发布应用”因品牌资料不完整而不可用，未进入验证。v1.0 改为自部署后，这条路线暂停；如果以后要做公开托管版，再从这里继续。

验证材料草案：应用用途为个人学业管理——读取本人学校邮件以展示作业、考试、截止和邮件依据；读取本人选择的日历以避免冲突；用户确认执行计划后写入系统管理的日程；仅向用户配置的收件人发送提醒。模型接口保留，当前版本不启用模型分析。演示视频需覆盖：登录、同步邮件、展示邮件、断开连接；显式配置收件人、预览提醒、投递记录；日历列表与范围选择；计划预览、确认、Google 日历结果、删除意图。

数据说明：个人令牌在本机 Windows 凭据管理器；邮件、作业和日历映射在本机 SQLite。默认后台只监听 loopback；远程看板独立登录且默认只读。没有模型数据发送。

## 来源

- [Get started with the Google Auth Platform](https://support.google.com/cloud/answer/15544987?hl=en)（Personal 模式、Get started 各项）
- [Manage App Audience](https://support.google.com/cloud/answer/15549945?hl=en)（Testing / In production、100 个测试用户、7 天过期、Publish app）
- [Manage OAuth Clients](https://support.google.com/cloud/answer/15549257?hl=en)（Create client、Desktop app、密钥只显示一次）
- [Unverified apps](https://support.google.com/cloud/answer/7454865?hl=en)（未验证提示、100 用户上限）
- [OAuth 2.0 for Mobile & Desktop Apps](https://developers.google.com/identity/protocols/oauth2/native-app)（loopback 回调、PKCE）
- [Using OAuth 2.0 to Access Google APIs](https://developers.google.com/identity/protocols/oauth2)
