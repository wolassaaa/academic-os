# Windows 免安装试用版

本包适用于 Windows x64，内置 Python 运行时、依赖和界面资源。无需安装 Python、pip 或 Node；启动和本地事项管理不下载依赖。Gmail、Moodle、Google/飞书同步及远程公网访问仍需联网和相应授权。

## 三步使用

1. 解压**整个文件夹**到可写的本地位置，例如桌面或 `D:/Apps/AcademicOS`。
2. 双击 **AcademicOS.exe**。程序打开小窗口并自动打开浏览器工作台。
3. 首次在浏览器设置用户名和至少 8 位密码。

不要只复制 EXE，旁边的 `_internal` 包含运行依赖，需要一起保留。关闭浏览器后后台仍运行；小窗口中的“停止并退出”会安全关闭后台。“忘记密码 / 重置”可以直接设置新密码，不需要旧密码；重置后本地、远程浏览器需重新登录。

初始为 shadow、模型分析关闭，包内没有真实账号凭据或学业数据。程序首次启动后才在同目录创建 `config.json` 和 `data`。关闭程序后可以备份此目录；Windows Credential Manager 中的凭据不随文件夹复制，需要在新电脑重新授权。已有 Hermes 数据按运行手册导入，不自动覆盖。

## 升级与回滚

v1.0 起按下面的步骤升级。2026-12-05 在复制数据上实际演练过 v0.10 → v1.0 → 回滚 → 再升级，记录见 [DRILL-v1.0.md](DRILL-v1.0.md)。

**升级**

1. 在启动窗口点“停止并退出”。尽量不要直接结束进程。万一被强制结束或断电，下次启动会接管上次留下的 Worker 租约，不用等它过期；上次没跑完的同步任务会马上重试。
2. 把旧版文件夹里的 `config.json` 和整个 `data` 文件夹**复制**一份到别处，例如 `D:/Backup/AcademicOS-2026-12-25`。也可以额外用旧版执行 `./AcademicOS.exe --cli --config config.json backup <新的空目录>`。v0.10 → v1.0 的迁移不会自动生成升级前备份。
3. 把新版 ZIP 解压到**新的文件夹**，把 `config.json` 和 `data` 复制进去。不要解压覆盖正在用的文件夹，也不要用构建脚本输出到它。
4. 双击新版 `AcademicOS.exe`。首次启动会自动迁移数据库（v1.0 新增 KPI 历史相关的三张表）。凭据在 Windows 凭据管理器里，不随文件夹走，同一台电脑上不用重新授权。

**回滚**

数据库被新版迁移过以后，**不能**在原目录上用旧版 `restore` 恢复：旧版会报 `incompatible_backup_schema`。可用的两种方式：

- **方式 B（推荐）**：停止新版 → 回到旧版文件夹，用第 2 步复制出来的 `data` 和 `config.json` 替换 → 启动旧版。升级后产生的新数据会丢失。
- **方式 A**：新建一个空目录，放一份 `config.json` 并把其中的 `data_dir` 改成这个新目录下的 `data`，然后用旧版执行 `--cli --config <新目录>/config.json restore <第 2 步的备份目录>`，再用这个配置启动。恢复会使所有浏览器会话失效，需要重新登录。

只换回旧版 EXE、不换数据库，旧版也能打开，但它不维护新表，以后再升级时 KPI 历史会断档，不建议这样做。

**更早版本的说明**：从更早的预览版升级时，数据库首次增加标签／feed 扩展前会自动保存 `data/backups/before-tags-digest-*.sqlite3`；邮件分类迁移另有 mail-triage 备份。旧程序不理解新标签关系，不应直接继续写升级后的数据库。标签在“高级核对工具 → 标签管理”创建，在“作业与截止 → 标签”多选；邮件页“生成内容简报”沿用当前筛选。

默认管理端口 8765、只读端口 8766。桌面启动时如果 8765 被其他程序占用，工作台本次临时改用一个空闲端口，但不写回 `config.json`，下次启动仍先用 8765。只读端口（以及开启时的 Agent 网关端口）不会自动更换，因为 `tailscale serve` 指向的就是它：8766 被占用时，只读看板本次不启动，小窗口会写明是哪个端口被占用。小窗口同时显示工作台和只读看板的实际地址，两个实际端口也写在 `data/runtime.json`；Moodle 学校登录回传和本机 MCP 会按这个文件找到正在运行的后台。打不开时再双击一次 AcademicOS.exe：同一数据目录重复打开会验证已有后台并打开其工作台。不同数据目录仍是不同实例，不能同时开启同一账号的 live 写入。程序不会杀死其他进程。CLI `run` 和 Windows 服务不换端口，任一端口被占用就报错退出；`run` 启动成功后会打印实际地址。

本包不会注册 Windows 服务、修改开机启动或发布 Funnel。保持小窗口运行即可试用；远程看板使用配置中的实际 dashboard_port 独立入口。正式无人值守部署的 SCM、HTTPS 和第二台物理电脑验收仍按 [部署文档](DEPLOYMENT.md) 与 [运维文档](OPERATIONS.md) 完成；便携启动器不是 SCM 服务安装器。

v1.0 公开发布包**不带** Google OAuth 客户端。每个人用自己的 Google Cloud 项目建桌面客户端，在“账号与同步”里上传 JSON，步骤见 [自建 Google OAuth 客户端](GOOGLE-AUTH-RELEASE.md)。网络默认自动检测，一般不用填代理。

## 高级入口

包内仍保留统一 CLI 和 Agent 接口，无需系统 Python：

```powershell
./AcademicOS.exe --cli --config config.json check
./AcademicOS.exe --cli --config config.json backup backups/before-upgrade
./AcademicOS.exe --cli --config config.json reset-password
./AcademicOS.exe --mcp --token-ref local-agent
./AcademicOS.exe --diagnose
```

`--diagnose` 只使用临时数据和本机 HTTP，检查内置 GUI、TLS 证书、Credential Manager 后端、MCP、启动/停止/重启、8 位登录、持久化、只读权限、Markdown、Moodle 独立进程及模型关闭；不读取你的账号凭据，不访问学校服务。

用 `-SelfHosted` 构建的包（v1.0 公开发布包）里没有 OAuth 客户端，`--diagnose` 会改为检查 `self_hosted_no_bundled_client`：确认包里和全新凭据库里都没有任何客户端。

## 开发者重建

```powershell
.venv/Scripts/python.exe -m pip install '.[build]'
./scripts/build-portable.ps1 -SelfHosted -OutputRoot dist/release-v1.0.0
Compress-Archive -Path dist/release-v1.0.0/AcademicOS -DestinationPath dist/release-v1.0.0/AcademicOS-v1.0.0-win-x64.zip
(Get-FileHash dist/release-v1.0.0/AcademicOS-v1.0.0-win-x64.zip -Algorithm SHA256).Hash.ToLower() + '  AcademicOS-v1.0.0-win-x64.zip' | Set-Content -Encoding ascii dist/release-v1.0.0/AcademicOS-v1.0.0-win-x64.zip.sha256
```

公开 Release 必须加 `-SelfHosted`：不加时脚本会从构建机的凭据管理器导出维护者的 OAuth 客户端打进包里，只适合维护者自用的私有包。在 2026-12-05 的预演里，构建约 52 秒，文件夹约 47 MB，ZIP 约 25 MB。

构建使用 PyInstaller 6.22.3 文件夹模式，运行时随包附带。[上游说明](https://pyinstaller.org/en/stable/operating-mode.html)。构建输出限于项目 `dist` 子目录；若目标含用户配置、数据或数据库，脚本拒绝覆盖。依赖许可随 `licenses` 文件夹保留。当前验证为本机 Windows x64 的独立目录与去除 Python PATH 的运行测试，不等同于第二台物理电脑验证。
