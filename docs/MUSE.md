# 让常开的个人 Agent 直接盯 Moodle（Muse、Hermes、OpenClaw、cron）

适用场景：你已经有一个 24 小时开着的地方（Meta Muse 的云电脑、跑 Hermes 或 OpenClaw 的云主机、一台常开的 Linux），想让它盯着 Moodle：有新作业、截止改了要告诉你，快到截止还没交要提醒你。不需要 Academic OS，也不需要你的电脑开着。

```
常开的云电脑 / 云主机 ──定时运行──> scripts/agent/moodle_watch.py ──HTTPS──> 学校 Moodle（只读）
                       <──输出要说的话── 调度器原样转发到你的 IM / 邮箱
```

邮件交给 Agent 自带的邮箱连接，这个脚本不碰邮件。

## 先看学校 Moodle 自带的够不够

- **Moodle 4.5 及以上**自带三种学生作业通知：截止前 48 小时、截止前正好 7 天、截止后还没交（只在 cut-off 之前）。时间点不能改，走网页、邮件还是手机推送看你的通知偏好。已知缺陷：不认老师给单个学生的延期（MDL-85113，未修）。
- **日历导出**：Moodle 日历页可以导出一个带令牌的 iCal 订阅链接，贴进 Outlook 或 Google 日历，作业和测验截止会自动出现。
- 学校站点的版本和这些通知有没有被关掉，要自己在 Moodle 的“偏好设置 → 通知偏好”里看。

这两样够用，就不需要这个脚本。它多做的是：截止时间被老师改了会告诉你（并按新时间重新提醒）、已经交了就不再提醒、提醒档位可以自己定、只读不写，全部是确定的程序逻辑，不经过模型。

## 脚本做什么

`scripts/agent/moodle_watch.py` 是一个文件，只用 Python 标准库（3.8+），不依赖 Academic OS。

| 命令 | 在哪里跑 | 做什么 |
|---|---|---|
| `login --site <学校 Moodle 地址>` | 你自己的电脑，一次 | 打开学校的正常登录页，登录后拿到 Moodle 手机 App 令牌，只显示一次 |
| `check` | 云电脑 | 测一次连通，返回站点名和课程数 |
| `run` | 云电脑，定时 | 读课程、作业（含你自己的提交状态）、测验、“需要处理”的时间线和各门课的成绩与老师评语，和上一次比，输出新增、改动、消失、新出分、该发的截止提醒和接下来 14 天的截止 |
| `done <id>` | 云电脑 | 你自己说这一项做完了（例如 `done assign:101`），之后不再提醒；`--undo` 撤销 |

**什么算截止**：作业的截止时间、测验的关闭时间，以及时间线里类型为 due、close、closesubmission、closeassessment 的事件。“开放”类事件（open、opensubmission、openassessment）和给批改人的“待批改”事件（gradingdue，助教、老师才有）永远不算截止。互评的“提交截止”和“评审截止”各算一项，不会只留一个。时间线里的其它事件（比如老师设的“预计完成日期” expectcompletionon）不单独成项：它们并进同一个活动，标记“还没做”；只有这个活动没有别的截止时，才用它的日期。截止已经过去 30 天以上的项目直接丢掉，不报消失。课程的结束日期过了也照样读，因为学期末还可能有截止。

**提醒**（`--remind`，默认 `72,24,3`，单位小时；加上 `0` 表示截止后 48 小时内还没交再提醒一次）：

- 每一项、每个截止时间、每一档最多提醒一次（老师把作业暂时隐藏再放出来，也不会重发）；老师延期后按新时间从头开始。
- 停发的依据，按顺序：
  1. 你用 `done` 标记过。
  2. 这一项还在 Moodle 的“需要处理”时间线里：说明没交，照常提醒。
  3. 不在时间线里的作业和测验：到某一档要发时，才问一次学校的记录（作业的提交状态、测验有没有完成的作答）。学校说交了就不再提醒；说没交就照样提醒，但注明“已不在时间线里，如果已经完成或不用你交，请忽略”。离开时间线不等于交了（“查看即完成”的活动打开一下就会离开），但 Moodle 也会把你自己勾了完成的活动、你不是学生的课（比如当助教）里的活动排除在时间线外。确实不用交的，用 `done` 标记。
  4. 学校的记录读不到时照样提醒，并注明“如果已经交了请忽略”：漏一次截止比多一条消息代价大。
- 电脑或云主机停了一阵再跑，只发当前这一档，不会把错过的几档一起补发。
- Moodle 读不到的时候（令牌失效、学校维护），按最后一次读到的数据继续提醒，并注明数据是什么时候的。
- 这些记录都在状态文件里，不靠 Agent 记忆。

**输出**：

- `run` 最后一行是一个 JSON。`notify` 为 true 才需要告诉你（有变化、有提醒、出了要报的错误、错误恢复了），`summary` 是可以直接转述的中文。
- 读取失败时 `ok` 为 false，以前读到的作业原样保留，所以学校维护或网络断掉不会被当成“作业都没了”，恢复后也不会当成“全是新作业”。只有一部分读失败（测验接口、时间线、某一门课的作业或成绩）时，只有那一部分沿用上次的数据。
- 同一个错误 24 小时内只报一次。连不上学校、学校返回维护页这类暂时问题（两种交替出现也算同一次），持续 3 小时以上才报。报过的错误恢复时会说一句“已恢复”。
- `run --quiet` 只打印要告诉你的中文，没有要说的就什么都不打印，并且已知错误也返回 0、不写 stderr；学校地址不是 https、`utc_offset` 写错、配置文件不是有效 JSON、`--remind` 写错这类设置错误也一样，按上面的规则用中文说一次（`--remind` 写错时先按默认档位提醒）。`--empty-output NO_REPLY` 让它在没话说时打印 `NO_REPLY`（给需要静默标记的调度器）。不带任何参数运行脚本等于 `run --quiet`。这是给“把脚本输出原样转发、不调用模型”的调度器用的。
- 脚本自己的 bug 只打印一行固定的中文并返回 3，详情写进状态文件旁边的 `moodle-watch-error.log`，不会把 traceback 或令牌发进聊天。
- 一次运行最多 240 秒（`--budget-seconds`），单个请求最多 30 秒，避免撞上调度器的超时。同一个状态文件同时只跑一次，第二个直接安静退出。
- 状态先写到临时文件，打印成功后才替换旧状态，并保留一份 `state.json.bak`。所以打印失败不会丢掉这次的“新增”，状态文件坏了会自动用备份。
- “消失”只针对作业和测验，而且只看你选了的课：论坛帖子做完离开时间线、截止过了很久，都不算消失。

只会调用 8 个只读接口：`core_webservice_get_site_info`、`core_enrol_get_users_courses`、`mod_assign_get_assignments`、`mod_quiz_get_quizzes_by_courses`、`core_calendar_get_action_events_by_timesort`（时间线按 50 条一页翻完，最多 20 页）、`mod_assign_get_submission_status`、`mod_quiz_get_user_attempts`、`gradereport_user_get_grade_items`。学校没开放后五个中的某一个时，跳过这一项并写进 `warnings`（同一个错误只写一次），作业照常读。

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

- 令牌是 Moodle 手机 App 的完整令牌。脚本只读，但令牌本身能做 App 能做的事，比如提交作业、发帖。交给云端 Agent 就是交给它的服务商保管；Meta 说明它不审核自定义连接器。
- 令牌有效期由学校设置（Moodle 默认 3 个月）。过期后 `run` 会报 `invalidtoken`，按提示在自己电脑上重新 `login`。
- 学校发给同一个账号的 App 令牌很可能是同一个，Academic OS 用的也是它。在 Moodle 的“安全密钥”页面撤销，两边会一起失效。
- 先确认学校的账号使用规定允许把 App 令牌交给第三方服务。

## 第 1 步：在自己电脑上拿令牌

Windows 上直接用 Python；WSL 或 macOS 上加 `--paste`，按提示粘贴浏览器最后跳转的 `moodlewatch://token=...` 链接。

```powershell
python scripts/agent/moodle_watch.py login --site https://<学校 Moodle 地址>
```

浏览器登录完会问是否打开 moodlewatch，选“打开”。终端最后一行是令牌，只显示这一次；同时存进 `%USERPROFILE%\.moodle-watch\config.json`（脚本会把这个文件设成只有你自己能读），方便你在本机先跑 `check`、`run` 试一下。

## 第 2 步：放到常开的地方

### 不调用模型（推荐）

调度器每次运行 `moodle_watch.py`（不带参数，或 `run --quiet`），有输出就原样发给你，没输出就不发。不耗模型额度，也不会被模型改写日期。

- **Hermes**：脚本放进 `~/.hermes/scripts/`，令牌写进 `~/.moodle-watch/config.json`（`chmod 600`）。
  ```bash
  hermes cron create "every 2h" --no-agent --script moodle_watch.py --deliver <你的渠道>
  ```
  Hermes 的 script-only 任务输出为空时不发消息，非零退出会发错误告警。
- **OpenClaw**：
  ```bash
  openclaw cron create "0 */2 * * *" --name moodle-watch --command "python3 ~/moodle-watch/moodle_watch.py run --quiet"
  ```
  `openclaw cron` 和 `openclaw automations` 是同一个命令的两种写法；command 负载不启动模型，非空输出才投递。投递到哪个渠道，按你的 OpenClaw 配置加参数。如果你的配置要求没话说时输出 `NO_REPLY`，在命令后面加 `--empty-output NO_REPLY`。
- **普通 Linux**：crontab 里每 2 小时跑一次，输出非空时用你习惯的方式发出去（邮件、`curl` 到 IM 机器人）。

### Meta Muse（经模型转述）

在 Muse 里粘贴下面这段（把 `<COMMIT>` 换成要用的版本，学校地址换成你的）：

> 请在你的云电脑上帮我建一个读 Moodle 的自定义连接器：
> 1. 下载 https://raw.githubusercontent.com/wolassaaa/academic-os/<COMMIT>/scripts/agent/moodle_watch.py 到 `~/moodle-watch/`。
> 2. 用安全凭据输入框向我要两个值，存进 Secure Credentials Store：`MOODLE_SITE`（https://<学校 Moodle 地址>）和 `MOODLE_TOKEN`。运行脚本时把它们作为环境变量传进去，不要写进文件、聊天或日志。
> 3. 运行 `python3 ~/moodle-watch/moodle_watch.py check`，把最后一行 JSON 里的 `summary` 告诉我。
> 4. 建一个每 2 小时一次的定时任务：运行 `python3 ~/moodle-watch/moodle_watch.py run --quiet`。有输出就把输出原文发给我，不要改写日期和时间；没有输出就什么都不说。
> 5. 这个令牌只用来运行这个脚本。不要用它调用其它 Moodle 接口，不要替我提交作业、发帖、改任何东西。

## 不用了的时候

删掉定时任务和凭据；必要时在 Moodle 个人资料 →“安全密钥”里撤销令牌（Academic OS 也要重新登录）。

## 没有验证的

- Muse 的自定义连接器、凭据存储和定时任务，Hermes 的 `--no-agent`、OpenClaw 的 command 负载：写法来自各自官方文档（2026-12 核对），没有在真实账号上走过。Hermes 的 `--script` 不能带参数（2026-12-15 按 Hermes 文档核对，见 [HERMES-REMOTE.md](HERMES-REMOTE.md)），所以上面用的是不带参数的默认行为。
- 真实学校站点：测试只用了本地假 Moodle。成绩、评语、提交状态和 `hsurr:` 替身的处理，是按 Muse 在 HKBU Moodle 上运行一周后的反馈实现的，本仓库这边没有用真实账号跑过。学校是否允许 `moodlewatch` 这个跳转、是否开放这 8 个接口，要第一次 `login`、`check` 时才知道。
- 状态文件要能留下来：如果调度器每次都在全新的沙箱里跑，脚本每次都会当成第一次运行，只发基线清单、永远不发“新增”。第一次运行的输出里会写出状态文件的路径，每次都看到这一条就说明它没保存下来，要把 `MOODLE_WATCH_HOME` 指到会保留的目录。
- Linux：只用标准库，Windows 专用的部分（登录时注册临时跳转）已隔开。CI 在 Ubuntu（Python 3.11）上对本地假 Moodle 跑这个脚本的回归测试；真实的 Linux 云主机上还没跑过。
- Moodle 把哪些作业排除在“需要处理”时间线外（已经完成、已经提交、不是这门课的学生），是按 Moodle 4.5 的 `mod_assign` 源码（`mod_assign_core_calendar_provide_event_action`）核对的（2026-12-15）；测验一侧没有查源码，也都没有在真实学校站点上核对。
