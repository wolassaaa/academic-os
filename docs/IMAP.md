# 用 IMAP + 应用专用密码收信（不需要 Google OAuth）

Academic OS 原来只能通过 Gmail API 读信，要先建 Google Cloud 项目、配 OAuth 客户端、过授权页。
这条路走不通时，可以改用 IMAP：给个人 Gmail 开两步验证，生成一个**应用专用密码**，Academic OS
用它通过 `imap.gmail.com:993`（SSL）只读地收信。

读到的信和 Gmail API 来源存成完全一样的格式，按同样的规则分流：学校发件人的信会生成邮件候选，
其他信只进邮件库、可搜索。邮件审核、候选理由、早报、Hermes 邮件推送都不用改。

> 学校邮箱通常不开放 IMAP，也不允许应用专用密码。推荐的做法是：让学校邮箱**自动转发**到个人 Gmail，
> Academic OS 读个人 Gmail。见下面第 4 步，务必读完其中的“手动转发会漏”。

## 设置步骤

### 1. 给个人 Google 账号开两步验证

打开 Google 账号 → **安全** → **两步验证**，按提示开启。没开两步验证就看不到“应用专用密码”。

### 2. 生成应用专用密码

两步验证开好后，打开 Google 账号的“应用专用密码”页面（在账号设置里搜索“应用专用密码”即可）。

1. 应用名称填一个你认得的名字，例如 `Academic OS`。
2. 点“创建”，页面会显示一个 16 位字母的密码（分成四组）。
3. 这个密码**只显示一次**。先别关页面，接着做第 5 步把它存进本机凭据管理器。

说明：

- 应用专用密码能登录你的整个 Gmail 邮箱（IMAP/SMTP），不只是只读。只读是 Academic OS 自己保证的
  （见“只读保证”），所以不要把它告诉别人，也不要贴进聊天、配置文件或截图。
- 不用了就回到同一页面删除它。**修改 Google 账号密码会让所有应用专用密码失效**，之后需要重新生成。
- 学校或公司管理的 Google 账号、开了“高级保护”的账号，可能不提供应用专用密码。

### 3. 确认 Gmail 的 IMAP 是开着的

新版 Gmail 默认开启 IMAP。如果你的 Gmail 设置里（齿轮 → 查看所有设置 → **转发和 POP/IMAP**）
还有“IMAP 访问”选项，把它设为启用并保存。

### 4. 把学校邮件自动转发到个人 Gmail

Academic OS 靠**发件人域名**判断一封信是不是学校通知（配置里的 `school_domains`，例如 `example.edu`）。
所以转发过来的信必须**保留原发件人**。

**会保留原发件人的方式（用这些）：**

- 学校邮箱是 Google Workspace（网页版 Gmail 界面）：设置 → 转发和 POP/IMAP → 添加转发地址 →
  填个人 Gmail → 去个人 Gmail 点验证链接 → 回来选“将收到的邮件副本转发到……”并“在收件箱中保留副本”。
  Gmail 的自动转发不会改发件人。
- 学校邮箱是 Outlook / Exchange：设置 → 邮件 → **转发** → 启用转发、填个人 Gmail、勾选保留副本；
  或者建一条收件箱规则，动作选“**重定向到**”。这两种都会保留原发件人。
  注意：规则里的“**转发到**”会把发件人改成你自己，不要用它。

**会漏掉候选的方式（不要用）：**

- **手动转发**：在学校邮箱里点“转发”按钮发给自己。转发后的信发件人是你自己的学校地址，
  里面的原发件人只是一段正文。这类信在个人 Gmail 里会被当成普通邮件，**不会生成候选**。
- 邮件客户端里“转发为附件”、或者复制粘贴内容重新发送，同理都会漏。

其他提醒：

- 学校可能禁止自动转发到外部地址。验证邮件收不到、或设置页提示被管理员禁用时，请联系学校 IT，
  或改为定期手动在学校邮箱里查信。Academic OS 不能绕过学校的限制。
- 转发过来的信有时会被 Gmail 放进垃圾邮件，而 Academic OS 默认只读收件箱（`INBOX`）。
  建议在个人 Gmail 建一个过滤器：发件人包含 `@你的学校域名`，操作勾选“**永不发送到垃圾邮件**”。
- 不要把个人邮箱自己的域名加进 `school_domains`，那样所有个人邮件都会变成候选。

### 5. 在 Academic OS 里添加账号、保存密码、测试连接

下面的命令在源码版写作 `academic-os --config config.json …`，便携版写作
`./AcademicOS.exe --cli --config config.json …`。示例里的地址都是虚构的，换成你自己的。

**添加账号**（只写配置，不涉及密码；改配置前先停止 Academic OS，改完再启动）：

```powershell
academic-os --config config.json imap-account personal-gmail --username you@example.test --school-domain example.edu
```

- `personal-gmail` 是本地账号 ID，只能用字母、数字、`-`、`_`，不能和已有的 Google 账号 ID 重名。
- `--school-domain` 可以写多次，子域名自动包含（写 `example.edu` 也会匹配 `mail.example.edu`）。
  不写时沿用 Gmail API 来源的默认学校域名。
- 可选：`--host`（默认 `imap.gmail.com`）、`--port`（默认 `993`）、`--folder`（默认 `INBOX`，只支持英文文件夹名）。
- 再次运行同一个命令可以修改；`--remove` 删除账号并删掉它保存的密码。

**保存应用专用密码**（隐藏输入，不显示、不记日志；四组之间的空格会自动去掉；服务运行中也可以执行，下一次同步生效）：

```powershell
academic-os --config config.json imap-password personal-gmail
```

删除密码：

```powershell
academic-os --config config.json imap-password personal-gmail --delete
```

**测试连接**（只登录一次再退出，不读信）：

```powershell
academic-os --config config.json imap-test personal-gmail
```

输出只有三种结果：`成功`、`认证失败`（密码错、已撤销、或还没保存密码）、`网络失败`
（连不上 `imap.gmail.com:993`，检查网络或防火墙）。为了不泄露任何细节，不会显示服务器原文。

之后启动 Academic OS，它会和其他来源一起每 5 分钟同步一次（`sync_interval_seconds`）。

## 它怎么工作

- **只读保证**：文件夹用 `EXAMINE`（只读打开），正文用 `BODY.PEEK[]` 取，不会把信标成已读，
  不移动、不删除、不加标签。Academic OS 不会用这个密码发信。
- **增量**：记住每个文件夹的 `UIDVALIDITY` 和已读到的最大 UID，下次只取新 UID。第一次同步读最近 30 天。
  服务器重新编号（`UIDVALIDITY` 变化）时重扫最近 30 天，已入库的信按邮件身份去重，不会重复入库、
  不会重复生成候选和到信通知。
- **邮件身份**：Gmail 服务器上用 `X-GM-MSGID`（转成十六进制，就是 Gmail API 的邮件 ID，候选里的
  “在 Gmail 中打开”链接可直接用）；其他 IMAP 服务器用 `Message-ID` 头。
- **解码**：支持 UTF-8、GBK/GB2312、base64、quoted-printable 和 RFC 2047 编码的标题/发件人；
  优先取纯文本正文，只有 HTML 时去掉标签后使用，附件不读。
- **分流**：和 Gmail API 来源共用同一段代码：学校发件人 → `email_records` 生成日期候选，
  以 `gmail:<账号ID>` 入库，进邮件审核；其他发件人只进邮件库。
- **密码**：只存在 Windows 凭据管理器（`academic-os-v2` / `imap-<账号ID>`）。配置文件里只有引用名，
  `config.json` 出现 `password` 字段会直接拒绝启动。日志、审计、错误信息、API 返回和备份都不含密码；
  `/api/v1/connections` 只返回 `password_set: true/false`。

## 出错时

| 健康页 `gmail:<账号ID>` 的错误 | 含义 | 怎么办 |
|---|---|---|
| `imap_reauthorization_required` | 登录被拒，或还没保存密码 | 重新生成应用专用密码 → `imap-password` → `imap-test` |
| `imap_network_failed` | 连不上服务器 | 检查网络；下次同步会自动重试 |
| `imap_folder_unavailable` | `--folder` 指定的文件夹不存在 | 改回 `INBOX` 或正确的英文文件夹名 |
| `imap_protocol_error` | 服务器返回了无法处理的响应 | 下次同步会重试；持续出现请反馈 |

认证失败会走和 Google 授权失效相同的“需重新授权”告警：工作台（以及已配置的飞书/邮件）各提醒一次，
提示你重新设置应用专用密码；成功同步后发一条“已恢复”。它也计入周报的 H1（需重新授权次数）、
H3（同步成功率，来源 `gmail:<账号ID>`）和 H6（过期来源）。

## 和 Google OAuth 方式的区别

| | IMAP + 应用专用密码 | Gmail API（OAuth） |
|---|---|---|
| 准备工作 | 两步验证 + 生成一个密码，几分钟 | 建 Google Cloud 项目、OAuth 客户端、同意屏幕 |
| 权限范围 | 密码本身能读写整个邮箱，只读靠 Academic OS 保证 | 授权时就限定为只读邮箱（另加发信、日历） |
| 失效 | 删除该密码或修改 Google 账号密码时失效 | Testing 状态的应用约 7 天失效，需定期“修复授权” |
| 能做的事 | 只收信 | 收信，还能读写 Google 日历、发提醒邮件 |
| 学校邮箱 | 通常不可用，需自动转发到个人 Gmail | 同样取决于学校是否允许第三方应用 |
| 网络 | 直连 `imap.gmail.com:993`，不走 `google_proxy` | 走 HTTPS，可用 `google_proxy` |

两种方式可以同时用在不同账号上，但同一个邮箱不要两种都配，否则同一封信会以两个账号各存一份。
需要 Google 日历同步或邮件提醒时，仍然要为那个账号配置 OAuth。
