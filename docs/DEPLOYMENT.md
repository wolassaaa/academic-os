# Windows 部署

## 本机启动

安装 Python 3.11+，将源码解压到稳定的本地目录。不要把活动 SQLite 放到网络共享或云盘同步目录。执行 `scripts/setup.ps1` 创建本机 `.venv` 并安装 Python 依赖，无需 Node。联网安装依赖后可运行离线本地工作台。

```powershell
./scripts/setup.ps1
.venv/Scripts/python.exe -m academic_os.cli --config config.json init --username owner
./scripts/run.ps1
```

初始化创建 `config.json` 和数据目录，交互设置密码；已有配置或已有 owner 不会被替换。先在 `http://127.0.0.1:8765` 登录，确认健康、来源和草稿；初期保持 `mode: shadow`。配置更改后重启进程，运行中不热更新。

两个端口始终绑定 `127.0.0.1`。禁止使用 `uvicorn --workers`、`--reload`、分别启动 Worker 或把两个应用分布在两台机器；正式运行唯一入口为 CLI `run` 或 Windows 服务。OS 文件锁保护运行与离线维护，Worker 另有数据库租约。服务、CLI 不可同时运行同一数据目录。异常退出后 OS 锁自动释放；重新拿到实例锁的进程会接管上次留下的未到期 Worker 租约，不用等租约超时。不要手工启动第二个写入者。

## 凭据与提供方

凭据存入 Windows Credential Manager，service 名固定 `academic-os-v2`，配置只存 `secret_ref`。所有 secret 值由 `getpass` 隐藏输入：

```powershell
.venv/Scripts/python.exe -m academic_os.cli secret google-personal
.venv/Scripts/python.exe -m academic_os.cli secret feishu
```

Google 值为 JSON 对象 `client_id`、`client_secret`、`refresh_token`；飞书值为 JSON 对象 `app_id`、`app_secret`。不要把真实值写入命令参数、源码或 JSON 配置。Google refresh token 必须由自己的 OAuth 客户端授权取得，具备实际所需 Gmail 读取、日历及邮件发送权限；飞书应用须具备目标日历、消息权限并在租户启用。这些授权需用户完成，程序不代建第三方应用。

Google 账户配置使用 `id`、`secret_ref`、`gmail`、`school_domains`，日历配置按连接器约定设置；飞书配置使用 `secret_ref`、`calendar_id`、`chat_id`。仅 Google 客户端读取 `google_proxy`；飞书直连，避免把本机全局代理作为默认网络路径。没有凭据时保持账户列表和飞书配置为空。

## Windows 原生服务（可选，只能从源码安装，未验收）

在持有上述 Credential Manager 凭据的同一 Windows 用户身份完成安装。提升权限终端中显式执行，输入的是 Windows 账户密码，不是 PIN；该账户需要“作为服务登录”权限、对源码/venv 的读取执行权限和数据目录写权限。

```powershell
./scripts/service.ps1 -Action install -Config config.json -Account 'COMPUTER\owner'
./scripts/service.ps1 -Action start
./scripts/service.ps1 -Action status
./scripts/service.ps1 -Action stop
```

安装创建 pywin32 SCM 服务 `AcademicOSV2`，使用本机 venv 的 Python 调用原生 Service Control Dispatcher，延迟自动启动；失败后依次等待 60、120、300 秒重启，24 小时重置计数。安装本身不会启动服务。停止会关闭两个 HTTP 端并等待 Worker 清理租约；失败退出报告非零服务退出码供 SCM 恢复。检查 Windows 事件查看器及 `sc.exe qfailure AcademicOSV2`。不要使用 LocalSystem：其 Credential Manager 与桌面用户独立。复制源码后须在新电脑重新创建 venv、注册服务、录入凭据，不能复制旧 venv 或假设秘密随备份迁移。

本实现未自动安装/启动任何服务；实际 SCM 权限、开机启动、恢复和目标用户 Credential Manager 必须在目标电脑验收。

## Tailscale HTTPS 远程看板

先完成本地 owner 初始化、登录和安全密码配置，再开放远程看板。默认用 `tailscale serve`：只有登录了你 tailnet 的设备能访问，访问的手机或电脑要装 Tailscale 并登录同一账号。

```powershell
tailscale serve --bg --https=443 http://127.0.0.1:8766
tailscale serve status
```

`status` 里这一项不应带 Funnel 标记。关闭用 `tailscale serve --https=443 off`。

**不推荐：`tailscale funnel`（公网）。** Funnel 会把远程看板的登录页放到公网上，任何人都能打开它、反复试你的密码，唯一的保护就是看板密码；经 Funnel 的请求没有 tailnet 身份，只能看只读概览，“现在”页和远程完整模式都用不了。只有确实要从装不了 Tailscale 的设备临时访问时才用：`tailscale funnel --bg http://127.0.0.1:8766`，用 `tailscale funnel status` 检查，用完立刻 `tailscale funnel reset` 关闭。Funnel 需要 tailnet HTTPS 证书和 Funnel 权限，见 [官方 Funnel CLI](https://tailscale.com/docs/reference/tailscale-cli/funnel) 和 [官方 Funnel 前提](https://tailscale.com/docs/features/tailscale-funnel)。

**只允许代理 8766，绝不代理 8765。** 保持 `secure_cookies: true`。远程访问 HTTPS 地址并重新登录，确认匿名访问 `/api/v1/dashboard` 返回 401，远程 `/api/v1/items` 与 `/api/v1/setup` 返回 404，HTTP 管理 API 不在代理目标。API Bearer token 不能登录远程只读端。Tailscale 自身的 Windows 无人值守设置另按官方文档配置。

程序不会替你执行任何 `tailscale` 命令。证书和手机访问在你自己的设备上实际验证前，应记录为未验收。

### 远程完整模式（只在 tailnet 内）

在 config.json 里设置 `"remote_access": "full"`（建议同时设置 `"remote_allowed_logins": ["你的 Tailscale 登录名"]`），并用上面的 `tailscale serve --bg --https=443 http://127.0.0.1:8766`，**不要用 funnel**。

- 开放的内容：tailnet 用户登录后可以使用看板、事项、邮件原文和健康状态，并能做日常操作：完成 / 重新打开、邮件候选核对、标签、重点、立即同步。
- 判断依据是 `Tailscale-User-Login` 身份头：serve 会为 tailnet 用户加上它，并剥掉客户端伪造的同名头；Funnel 流量没有这个头，自动退回只读概览。
- 账号连接、OAuth / Moodle 登录、配置、令牌、备份恢复和 Agent 接口，在远程端一律返回 404。
- 远程会话仍需登录，写操作仍要求 CSRF、版本号和幂等键；Agent 的 Bearer 令牌在远程端无效。
