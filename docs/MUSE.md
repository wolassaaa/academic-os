# 让 Muse 这类常开的云端 Agent 直接读 Moodle

适用场景：Academic OS 仍然在你自己的电脑上，是主服务；但电脑有时关机，你希望这段时间里仍有人盯着 Moodle。Meta Muse 这类个人 Agent 自带一台 24 小时开着的 Linux 云电脑，可以让它定时运行一个小脚本，直接读 Moodle。

```
Muse 的云电脑（Linux，24 小时） ──定时运行──> scripts/agent/moodle_watch.py ──HTTPS──> 学校 Moodle（只读）
你的电脑 ──────────────────────> Academic OS（照常运行，开机后自己同步）
```

两边读的是同一个 Moodle，各自独立，不互相同步，也不需要 Tailscale 或公网端口。邮件交给 Muse 自带的邮箱连接，这个脚本不碰邮件。

## 脚本做什么

`scripts/agent/moodle_watch.py` 是一个文件，只用 Python 标准库（3.8+），不依赖 Academic OS。

| 命令 | 在哪里跑 | 做什么 |
|---|---|---|
| `login --site <学校 Moodle 地址>` | 你自己的电脑，一次 | 打开学校的正常登录页，登录后拿到 Moodle 手机 App 令牌，只显示一次 |
| `check` | 云电脑 | 测一次连通，返回站点名和课程数 |
| `run` | 云电脑，定时 | 读课程、作业（含你自己的提交状态）、测验、“需要处理”的时间线和各门课的成绩与老师评语，和上一次比，输出新增、改动、消失、新出分和接下来 14 天的截止 |

`run` 最后一行永远是一个 JSON：`changed` 为 true 才需要告诉你，`summary` 是可以直接转述的中文。读取失败时 `ok` 为 false，并且不更新状态文件，所以学校维护或网络断掉不会被当成“作业都没了”。

只会调用 7 个只读接口：`core_webservice_get_site_info`、`core_enrol_get_users_courses`、`mod_assign_get_assignments`、`mod_quiz_get_quizzes_by_courses`、`core_calendar_get_action_events_by_timesort`、`mod_assign_get_submission_status`、`gradereport_user_get_grade_items`。学校没开放后四个中的某一个时，跳过这一项并写进 `warnings`（同一个错误只写一次），作业照常读。

### 成绩和评语

- 每门课读一次成绩。出了新分、改了分、老师补了或改了评语，都算变化；评语里的 HTML 会转成一行文字。JSON 里在 `grades` 的 `added`、`updated`、`removed`。
- 第一次读成绩（包括从没有成绩功能的旧版本升级上来）只记下已有成绩，不逐条报。
- 课程总分和分类小计标成 `total`，文字里写明“已含各单项，不要重复计算”，“新出分 N 项”也不算它们。
- 成绩项名字里写了满分（如 `(full mark: 30)`）而 Moodle 的满分是 100 时，百分比按名字里的满分算。
- 某门课这次读不到成绩，就保留它上次的成绩，不会报“成绩消失”。

### 提交状态

- 每个作业查一次你自己的提交状态，`submitted` 为 true / false，原始状态在 `submission_status`。从未交变成已交会作为改动报出来。
- 小组作业：组员替小组交了也算已交。这一点只在假 Moodle 上测过；如果学校这边仍显示你未交，以 Moodle 页面为准。
- 补交（Late / make-up）通道是单独的作业，通常是空的。它显示未交时，文字会写“不代表原作业未交”。
- 学校不开放这个接口或这次读失败时，沿用上次知道的状态，不会报成改动。

### 网络和凭据

- 脚本跟随环境里的代理设置（`HTTPS_PROXY`、`NO_PROXY` 等），云电脑只能通过代理出网时也能用；本地直连不受影响。
- Muse 的安全凭据存储给脚本的是以 `hsurr:` 开头的替身，出网时只替换 URL 里的值。遇到这种令牌，脚本改用 GET，把令牌放在 `wstoken` 查询参数里；普通令牌照旧只放在 POST 正文里。

## 先知道的风险

- 令牌是 Moodle 手机 App 的完整令牌。脚本只读，但令牌本身能做 App 能做的事，比如提交作业、发帖。交给 Muse 就是交给 Meta 的云端保管；Meta 说明它不审核自定义连接器。
- 学校发给同一个账号的 App 令牌很可能是同一个，Academic OS 用的也是它。在 Moodle 的“安全密钥”页面撤销，两边会一起失效，之后两边都要重新登录。
- 先确认学校的账号使用规定允许把 App 令牌交给第三方服务。

## 步骤（约 10 分钟）

**1. 在自己电脑上拿令牌**（Windows 上直接用 Python；WSL 或 macOS 上加 `--paste`，按提示粘贴浏览器最后跳转的 `moodlewatch://token=...` 链接）

```powershell
python scripts/agent/moodle_watch.py login --site https://<学校 Moodle 地址>
```

浏览器登录完会问是否打开 moodlewatch，选“打开”。终端最后一行是令牌，只显示这一次；同时存进 `%USERPROFILE%\.moodle-watch\config.json`，方便你在本机先跑 `check`、`run` 试一下。

**2. 在 Muse 里粘贴下面这段**（把 `<COMMIT>` 换成要用的版本，学校地址换成你的）

> 请在你的云电脑上帮我建一个读 Moodle 的自定义连接器：
> 1. 下载 https://raw.githubusercontent.com/wolassaaa/academic-os/<COMMIT>/scripts/agent/moodle_watch.py 到 `~/moodle-watch/`。
> 2. 用安全凭据输入框向我要两个值，存进 Secure Credentials Store：`MOODLE_SITE`（https://<学校 Moodle 地址>）和 `MOODLE_TOKEN`。运行脚本时把它们作为环境变量传进去，不要写进文件、聊天或日志。
> 3. 运行 `python3 ~/moodle-watch/moodle_watch.py check`，把最后一行 JSON 里的 `summary` 告诉我。
> 4. 建一个每 2 小时一次的定时任务：运行 `python3 ~/moodle-watch/moodle_watch.py run`，读最后一行 JSON。`changed` 为 true 时把 `summary` 发给我；为 false 时什么都不说；`ok` 为 false 时把 `summary` 告诉我，同一个 `error` 一天最多提醒一次。
> 5. 这个令牌只用来运行这个脚本。不要用它调用其它 Moodle 接口，不要替我提交作业、发帖、改任何东西。

**3. 不用了的时候**：让 Muse 删掉定时任务和凭据；必要时在 Moodle 个人资料 →“安全密钥”里撤销令牌（Academic OS 也要重新登录）。

## 没有验证的

- Muse 的自定义连接器、凭据存储和定时任务的具体界面，来自 Meta 帮助中心和第三方文章（2026 年 9–12 月），没有在真实 Muse 账号上走过。
- 真实学校站点：测试只用了本地假 Moodle。成绩、评语、提交状态和 `hsurr:` 替身的处理，是按 Muse 在 HKBU Moodle 上运行一周后的反馈实现的，本仓库这边没有用真实账号跑过。学校是否允许 `moodlewatch` 这个跳转、是否开放这 5 个接口，要第一次 `login`、`check` 时才知道。
- Linux：只用标准库，Windows 专用的部分（登录时注册临时跳转）已隔开，但还没在 Linux 上跑过。
