# 账号与同步后台

还没接任何来源时，本地入口打开“账号与同步”；接上来源以后，打开的是看板。这一页只做配置和维护：Moodle 登录、邮箱、日历范围、网络与运行记录。建议先连 Moodle，邮箱是可选的。模型分析关闭。

## Moodle

学校网址默认是 HKBU（`https://buelearning.hkbu.edu.hk`），可以改成你学校的 Moodle 地址。点击“学校网页登录”，在弹出的浏览器窗口里完成学校 SSO/MFA，允许浏览器打开 Academic OS。此操作为当前 Windows 用户注册 `academicos://` 回调，不需要管理员权限。

使用 Moodle 官方移动应用登录协议，回调校验一次性 passport，然后实际请求 `core_webservice_get_site_info` 与课程列表；验证成功才启用。学校若禁用移动服务、强制自己的客户端 scheme 或限制登录服务，网页登录不能绕过这些限制。也可以展开高级入口，验证并保存学校支持的移动服务 token。学校密码不会保存。

Moodle token 保存在 Windows 凭据库，采集通过独立只读进程读取课程、作业、截止和提交状态。移动网页登录的临时回调包含 token，由 Windows URI 协议交给启动器后直接发送到本地后台，程序不记录该 URI。不要复制或分享回调链接。

Moodle 连续 2 小时读不到（令牌失效、站点出错），或者从来没读成功过，会在工作台推送一次“读不到学校 Moodle”；配置了飞书或邮件时也会发。读通后再推一次“已恢复”。读不到期间来源显示“读取失败”，不会显示“正常”，早报也不会说“没有截止”。

学校登录用一个独立的 Edge/Chrome 窗口直连完成，不继承系统浏览器代理；Google 登录仍使用原有浏览器和自动网络策略。学校 SSO、密码与多因素验证由本人完成；窗口不会跳过证书验证或浏览器安全检查。这个独立浏览器配置保存在 `%LOCALAPPDATA%/AcademicOS/SchoolBrowser`，可能保留学校登录 Cookie；不复制或导入原有浏览器账号，不随发布包分发，也不随应用数据目录备份迁移。新电脑需重新登录。断开应用内学校连接不会同时清除该浏览器配置的 Cookie。

## 邮箱与 Google 日历（可选）

只想收邮件、不想建 Google Cloud 项目，用 IMAP + 应用专用密码，见 [IMAP 收信](IMAP.md)。要读写 Google 日历，用下面的 Google 登录：

1. 第一次使用先上传你自己的 Google 桌面 OAuth 客户端 JSON：还没上传过时，“Google 账号与日历”里会出现提示条“用 Google 登录前，要先上传桌面客户端 JSON”，在提示条里选择文件；以后要换客户端，在“高级维护：应用组件与网络”里重新上传。建客户端的步骤见 [自建 Google OAuth 客户端](GOOGLE-AUTH-RELEASE.md)。然后点击“登录 Google 账号”，在系统浏览器完成登录与授权，工作台自动更新连接状态。网络默认自动检测系统代理和直连，一般不用填代理。
2. 点击账号的“检查连接 / 选择日历”。后台实际读取 Gmail profile 和日历列表，选择要读取的日历和唯一一个可写日历。需要切换账号时先取消另一个账号的写入选择。
3. 正常同步自动刷新访问令牌。普通重连不强制确认权限；撤销授权、缺少权限或无有效离线令牌时点击“修复授权”。网络失败不删除账号或令牌。

这是自部署：API、桌面客户端、发布状态（Personal / Testing / In production）由你在自己的 Google Cloud 项目里管理，见 [自建 Google OAuth 客户端](GOOGLE-AUTH-RELEASE.md)。测试模式七天失效与未经验证警告是 Google 侧的条件，不能靠安装包规避。高级维护入口保留网络 auto/manual/direct 与更换客户端功能。

支持多个账号、重新登录、检查连接与断开。离线 refresh token 和客户端密钥存入 Windows 凭据库，页面/API/配置/导出不返回密钥。断开停止后续同步但保留历史记录，不等于撤销 Google 服务器授权；彻底撤销请到 Google 账号的第三方应用权限页面。

授权使用系统浏览器、loopback 回调和 PKCE。授权流程有效期 10 分钟，绑定发起授权的本地后台会话，单次使用；后台重启、退出登录、重置密码后需重新发起。Google 测试模式的离线授权可能按 Google 政策过期，需要重新登录。

## 运行方式

保存连接或日历范围后自动排队采集和同步，无需重启。进行中的只读请求可能先完成，断开后不再发起该账号的新一轮同步。后台默认仍为影子模式：真实读取，外部日历写入只预览。转入 live 按 [运维文档](OPERATIONS.md) 的切换流程停用旧的写入任务并备份，避免两套程序同时写入。此页面不自动停用旧任务或开启通知。

“检查并接入本机已有授权”只对作者早期的旧版安装有用（检查旧安装目录里的 Google 令牌和旧 Moodle 凭据库，联网验证成功才接入，不修改旧文件）；新用户直接登录即可。凭据库不会打包进便携 ZIP。

远程端默认只读（`remote_access` 为 `full` 时允许日常操作），账号管理只在主机本地后台提供；Agent 凭证没有账号管理权限。

参考：[Google 桌面 OAuth](https://developers.google.com/identity/protocols/oauth2/native-app)、[Google 日历列表](https://developers.google.com/workspace/calendar/api/v3/reference/calendarList/list)、[Moodle 官方移动登录实现](https://github.com/moodle/moodle/blob/MOODLE_405_STABLE/admin/tool/mobile/launch.php)。协议独立实现，没有复制 Moodle GPL 源代码。
