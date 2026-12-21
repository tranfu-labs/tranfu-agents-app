# AGENTS.md — TRANFU//AGENTS 项目操作手册(给 AI / 协作者)

TRANFU//AGENTS 是**自托管、厂商中立的团队 AI Agent 可观测看板**:每个 agent 上报极简状态事件到中心 collector,看板实时展示「谁在跑、用哪个 agent、当前哪一步、状态、活跃时长」与每个 agent 的治理详情(版本/终端/IM/MCP/技能),并提供独立 SKILLS 统计页(按 skill / 按人双视角)。MIT 许可。

> 改动前先读:本文件 + `docs/architecture/module-map.md`(模块边界/禁止依赖)+ `docs/adr/`(已定约束)。
> 业务规则事实来源是 `openspec/specs/<domain>/spec.md`;做需求/变更先在 `openspec/changes/<change-id>/` 写 proposal/design/tasks 再实现。

## 项目结构(根目录)
- `server/` — FastAPI collector + 看板服务端(单进程,既收事件又发页面与 API)。按 `openspec/specs/` 域分文件:`app.py`(组装入口 + 可变开关 + re-export)、`config.py`、`db.py`、`security.py`、`identity.py`、`profile.py`、`catalog.py`、`shim.py` + `routes/{ingest,admin,board,onboarding}.py`。详见 `server/AGENTS.md`。
- `Dockerfile`、`compose.yml`、`.env.example`、`server/requirements.txt` — 部署。
- `.github/workflows/ci.yml` — PR/main 跑编译 + pytest;`.github/workflows/deploy.yml` — push main 跑 pytest 卡口后构建并推 `ghcr.io/tranfu-labs/tranfu-agents-app:latest` + `:<sha>`(回滚用 sha tag);Coolify 本阶段仍用 `compose.yml` build 部署,GHCR 镜像备用。
- `frontend/` — React + TypeScript 看板 SPA(Vite 构建);FastAPI 在 `/` 与 SPA 深链提供 `frontend/dist`。
- `shims/` — 各客户端上报工具:`tf_profile.py`(探测)、`tf_report.py`(统一发射)、`tf_heartbeat.py`(按 session 的 turn 内心跳 daemon;周期心跳 no-spool,Stop/SessionEnd drain,孤儿/TTL idle 关段)、`tf_client.sh`/`wrapper/tf-run`(bash 封装)、`tf_hook.py`(Claude Code / Codex / Hermes 钩子分发;Hermes 链路另落 `~/.tranfu/logs/hermes-hook.ndjson` 常态诊断日志,见 ADR-0022)、`tf_rollout_scan.py`(Codex rollout Skill 补采,兼容旧 `function_call` 与 Desktop `custom_tool_call exec`)、`tf_hooks.py`(Hook JSON 幂等管理)、`tf_codex_hook_guard.py`(Codex 已信任 Hook 纯换序自愈 + LaunchAgent 健康守护,新 hash 只通知,见 ADR-0024)、`tf_selfupdate.py`(manifest 自更新 + 守护补齐)、`tf_dsh_event.py` + `tf_dsh_plugin.py` + `dsh/`(DSH 插件薄壳、事件分发器与经官方 `dsh plugin add link:` 的自动安装,见 openspec `dsh-runtime-hooks`)、`tf_skill_update.py`(每日调用 tfs 前备份 + 显式回滚 + 用户级调度;不复制 tfs 的 scope/hash 判断)、`tf_client.py`(python 客户端)、`claude-code/`(hooks.settings.json + README)、`mcp/`(MCP reporter server.py)。
- `install.sh` — 一键安装:按 `$SERVER/shims/manifest` 全量拉客户端到 `~/.tranfu`,写 shell rc,装完自动注册一次。
- 文档:`README`、`QUICKSTART`(队友 5 分钟接入)、`USAGE`(自然语言接入)、`DEPLOY`(部署)、`UPDATE`(更新现有部署)、`DEV-SETUP`(开发从零部署)、`PROTOCOL`(TATP 事件协议)、`SKILL.md`(给 agent 读的自助安装)、`llms.txt`/`robots.txt`。

## 常用命令
```bash
# 本地起服务端(看板 + API)
pip install -r server/requirements.txt
TF_KEY=devkey python -m uvicorn server.app:app --host 0.0.0.0 --port 8788

# 本地开发前端(另开终端;Vite 代理 /api、/v1、/shims 到 8788)
cd frontend && npm install && npm run dev

# 前端生产构建
npm --prefix frontend run build

# Coolify 部署:用根目录 compose.yml(Docker 多阶段构建 frontend 并复制 dist);给 server service 配 Domain: https://你的域名:8788

# 本地裸 Python 健康/接口自检
curl http://localhost:8788/healthz                      # ok
curl http://localhost:8788/api/state | head             # JSON
curl 'http://localhost:8788/api/agents?w=7d' | head     # Agents 近 7 天排行/统计 JSON
curl 'http://localhost:8788/api/skills?days=30' | head  # SKILLS 总览 JSON
curl http://localhost:8788/api/operator/alice | head    # 单操作员 SKILLS 详情(需已有数据)
curl http://localhost:8788/shims/manifest | head        # shim 版本清单

# 发一条测试事件
curl -s -XPOST http://localhost:8788/v1/events -H 'content-type: application/json' \
  -H 'X-TF-Key: devkey' -d '{"operator":"t","runtime":"claude-code","session_id":"s1","status":"running","task":"x","current_step":"y"}'
```

## 编码规范 / 约定
- **服务端只用标准库 + FastAPI/uvicorn**;数据库是单文件 SQLite(`$TF_DB`,默认 `tf.db`),不引入外部 DB/中间件。
- `/api/state` 与 `/api/state/stream` 是实时看板状态读路径,服务端必须做进程内 TTL 缓存(默认 `TF_STATE_TTL=1.5` 秒)与 single-flight 重算保护;前端优先 SSE,失败才回退 adaptive polling。快照保留 `agent_overview`(90 天 Agents 活跃/质量聚合)兼容;`/api/agents` 是 Agents 页面和外部消费者的独立指定窗口读接口,必须复用同一份最终身份卡片快照,不得复制身份/质量计算。
  纯心跳 `last_seen` 默认按 `TF_HEARTBEAT_BATCH_SECONDS=15` 秒批量写入 SQLite,状态/步骤变化、skill、profile、shim 版本变化仍即时落库;
  synthetic `running / turn heartbeat` 只可在同 session 最近非 synthetic active 事件后
  `TF_HEARTBEAT_MAX_SILENCE_SECONDS=14400` 秒内推进,terminal 后或超过上界一律 200 ignored;
  最后确认心跳必须取 SQLite 与 pending 中的较新时间,同一事件 pending 入队单调不减,即时写入不得被旧 pending 回退;
  任何新事件行插入前须固化旧行 pending 末点,flush 必须在全局写锁内完成 pending 快照与 SQLite commit,
  失败时保留 pending 且后台循环继续按间隔重试;
  同状态/同步骤距最后确认心跳超过 `STALE_SECONDS=180` 秒后恢复必须落新行并保留旧段末点;活跃时长先按 session 拆连续段并按上海统计日切分,
  再按最终身份 `operator + agent||runtime` 逐 session 累加,重叠区间不得去重,单 Agent 单日允许超过 86,400 秒;
  排行/趋势/八卡/明细/Agent 详情复用该日序列,迟到终态不得回填断线期间;
  响应 `now` 表示"上次服务端计算时间",不是每次请求的当前时间。`/healthz` 必须是 async 轻量 handler,
  固定返回 `ok`,不得打开 DB 或触发 IO,避免被 `/api/state` 聚合压力拖慢。
- `/api/skills` 是低频但重聚合读路径,必须优先通过 SQLite 组合索引与 SQL 预聚合优化,避免把 raw
  `skill_uses` 全历史逐行交给 Python 处理;不得优先用缓存掩盖聚合根因。只有 SQL/索引优化后仍无法达标时,
  才允许引入有界短 TTL 缓存(默认 5 秒,键按 `days/w/wstart/wend/rt/src/scope` 归一化)。
  `/api/skills` 与 `/api/skills/evidence` 可用 ETag / `If-None-Match` 做同 URL / 同参数 revalidate,但未经业务确认不得加会跳过服务端校验的 5-15 秒 TTL 或前端内存缓存。
- **shim 只用 Python 标准库,且绝不抛错**——上报/更新失败必须静默,不能影响使用者的 agent 运行。
- Skill 自动更新由 `tf_skill_update.py` 做用户级调度和更新前备份,实际更新只调用
  `tfs update --skills-only --json`;scope/runtime/version/hash/本地修改与更新资格均由 tfs 决定,本项目不得复制。
  备份目标优先取 `tfs update --skills-only --check-only --json` 返回的 `outdated.path`;仅旧版 `tfs <= 0.7.0`
  省略 `path` 时只读本地 `~/.tfs/installed.json` 按 `(name, runtime, scope)` 严格唯一匹配(不调用 `tfs installed --json`,
  不访问无关 project/Documents 路径,歧义/缺失/损坏一律 `update_plan_failed`)。仅当日干净成功后去重,失败与
  `completed_with_errors` 允许同日重试并保留 `last_error`/`last_failed_at` 供 `status --json` 展示;空计划不创建空备份
  也不淘汰既有真实备份,默认保留最近 3 个完整真实 run,rollback 只能由用户显式触发;任何 plan/备份/update/schedule 失败不得影响 Hook、上报或 agent。调用 tfs 时只为其子进程前置
  tfs 入口所在 bin 目录,使 NVM 等 `#!/usr/bin/env node` 安装在 LaunchAgent 极简 PATH 下可运行;
  不加载用户 `.zshrc` / `.bashrc`,不改变其它子进程环境。
- `shim_version` 是事件**顶层可选字段**(不再是 profile 子字段),`tf_report.py` 每次心跳兜底自动注入;
  服务端按身份 sticky(独立表 `agent_shim_versions`),profile 全量替换不得清掉它;前端三态判定
  `current` / `outdated` / `unknown`(字段缺失 = unknown,**不能**误判为 outdated)。
- Skill 统计口径:事件可选 `skill`(仅 Skill 名)+ 可选 `skill_mode ∈ {used,equipped}`;服务端写 `skill_uses`(一行=会话×Skill×mode,`(session_id, skill, mode)` 幂等,长期保留)。端点:`/api/state.skills`(兼容排行)、`/api/skills?days={7|30|90}`(旧兼容总览)、`/api/skills?w={today|this_week|last_week|7d|14d|30d|90d|custom}`(新版总览,skill/operator 两套 used-only 聚合,含 `Asia/Shanghai` `today`;按人聚合可用 `rt/src` 继承观察范围;`scope=new` 进入当前窗口历史首次 used 的可行动名单;`published_skills[]`/`current_published_skill_count` 使用 catalog `published_at` 统计当前窗口 `own|meta` 新发布 skill,发布但未使用也计入,`external` 不计入)、`/api/skills/evidence?kind=...`(当前窗口证据页 payload,used-only,支持 total/untracked/coverage/operators/avg_per_session/idle/unused_ratio/zero_install/top3/runtime/source)、`/api/skill/{name}`(used/equipped 分列,含 `Asia/Shanghai` `today`)、`/api/operator/{name}`(按人 used-only,空 operator 与 equipped 不计入)。`/api/state.leverage.assets` 与顶部 `N Skill 资产` 使用 used-only distinct skill;`skills_week` 与顶部 `+N 7天新发现` 使用当前 7 天窗口内历史首次 used skill;installed/profile-only/equipped-only 不计入 nav 数字。`skills_seen` 只保留为内部发现/安装痕迹,不得作为 nav 展示事实源。默认上报,本机 `TF_REPORT_SKILLS=0` 关闭;不得上报 Skill 参数/prompt/代码/输出。
  Skill slug 始终作为数据库、URL、筛选和治理 identity;所有含 Skill 的读侧对象同时返回
  `display_name/display_name_zh`,批量 payload 另返回 `skill_names`。公司库名称取 catalog 中由 `SKILL.md`
  导出的字段,非公司库由 profile 上报补充;中文按 `display_name_zh→display_name→slug`,英文反向回退。
  Claude Code 斜杠 skill 只从 transcript 中 `type=user` 且 `message.content` 起头斜杠命令三件套里的 `<command-name>` 标记采集,并过滤 `/clear`、`/usage` 等 Claude Code 内置 UI 命令;fixture、tool_result、assistant 文本中的同名标记不得采集。
  Codex Skill 使用在 `Stop` / `SessionEnd` 从 rollout 补采:旧格式只取 `function_call + exec_command` 的
  `arguments.cmd`,Desktop 新格式只取 `custom_tool_call + exec` 中代码态真实 `tools.exec_command(...)`
  的静态字符串 `cmd`;字符串/注释伪调用、动态命令、非 `cmd` 字段与 `apply_patch` 不得采集。
  不提供或执行批量历史回填;续聊旧会话在正常完整重扫时允许自然补记。
- 前端 React + TypeScript SPA;生产产物由 Docker/CI 构建,**仓库不提交 `frontend/dist`**。Agents 列表 `/agents` 是与 Skills 视觉语法对齐但业务组件独立的运营 dashboard:控制条(`q/status/signal/w/wstart/wend/sort`) → 单一八卡时间窗变化/快照 → 问题线索 → Agent 运行时长排行与按 Agent 分组的每日时长趋势 → 响应式 Agent 明细表,整行下钻 `/agent/:key`;页面独立请求 `/api/agents`,先渲染 loading skeleton,再用服务端同一窗口 payload 的 `summary/comparison/daily/ranking/agents/signals` 渲染全部统计区块,不得被全局 `/api/state` 首包阻塞。`ranking[]`、`agents[]` 与每日 Agent 分段必须显式带 `operator`,供页面及其它消费者组装身份信息;筛选状态不得持久化。深浅主题为三态 `system` / `light` / `dark`,用 `:root[data-theme]` CSS 变量驱动并设置 `color-scheme`;仅主题模式可用 localStorage key `tf-theme-mode` 保存 `system|light|dark`,其它前端状态仍不得持久化(见 ADR-0023)。品牌红 `--brand`(占位 `#ec1c2b`;实际值已挖出三档红 `#bd0d1c`/`#f42631`/`#ff2f37`,见 `frontend/public/favicon.svg`,CSS 占位是否切换走单独决策);logo 为内联红色 symbol。SKILLS 总览是证据导向 dashboard:控制条(含视角切换、时间窗、搜索、runtime、来源、Top N、隐藏 0 使用,不含环比开关) → 当前时间窗变化(标题从时间窗 i18n label 派生,每格 icon 进记录、短结论、不铺长 skill 名单,previous-window delta 默认开启;Skill 视角第 4 格为新增发布 Skill,跳 `/skills/new`) → 问题线索/按人使用线索(只显示事实值+记录 icon,不显示`看名单/看证据`等动作文案,不露具体 skill 例子,不做 KPI 评分;Skill 视角新增发布 Skill 入口跳 `/skills/new`;记录 icon 默认浅灰,hover/focus 才高亮) → 主分析区(排行 Bar/操作员排行 + 每日趋势图,按窗口长度切布局) → 待处理线索治理行(每类独立区块) → 来源/runtime Donut → 明细表 + Skill 抽屉 → 下沉公司库漏斗;`/skills` 首屏核心文案和时间窗口 label 必须随中英文切换,桌面/平板搜索字段 label+input 保持同一行,KPI 核心数值与记录 icon 保持同一行。`/skills`、`/skills/new`、`/skills/evidence`、`/skills/clues/:kind`、`/skill/:name` 与 `/operator/:name` 不得被全局 `/api/state` 首包阻塞,应先渲染自身 loading/skeleton 并并行请求 SKILLS API;刷新或返回页面可先展示同 URL 已校验旧 payload 作为过渡态,但后台仍必须向服务端 revalidate。桌面 `7d`/`14d` 及以下短窗口下排行和每日趋势左右并列,`30d` 及以上长窗口下二者上下堆叠。手机 `/skills` 控制条默认折叠为一行摘要,首屏先露问题线索和待处理线索,不先铺完整筛选表单;`/skills` 无窗口参数时前端默认 `w=7d`,图表轴使用服务端返回的 `window.start..window.end`,只有窗口右端等于 `today` 才标记"今日进行中";短窗口趋势图填满自身面板可视宽度且限制柱体最大宽度,长窗口在 `.chart-box` 内部横滚并默认显示最新日期。旧 `lens` 参数保留 no-op;未收录使用占比由当前时间窗变化、问题线索、待处理线索共同呈现,口径为当前 `w/days` 窗口内 `source=非公司库` 且 `mode=used` 的会话×skill 记录数 / 当前窗口全部 `mode=used` 记录数,`external` 与 `equipped` 不计入。`/skills/new` 继承当前窗口,展示 catalog `own|meta` 中按 `published_at` 落入窗口的新发布 skill 列表,发布但未使用也保留名单。`/skills/evidence` 继承当前窗口和筛选,用紧凑上下文摘要展示原始 used 记录;有 records 的 kind 第一屏先露 records 表,`Top skills / Top operators` 只作辅助分组,冲突 source 筛选由后端返回 `ignored_filters`。`/skills/clues/untracked|idle|zero-install` 是待处理线索三类详情页:旧 `/skills/evidence?kind=untracked|idle|zero_install` 兼容跳转到新路由;untracked 第一屏先露 Top Operators 并显示 `records/total · percent`,带 `skill=` 时隐藏 Top Skills;idle 第一屏展示 skill、安装人数、安装者、上次使用,不展示 Top Skills / Top Operators;zero-install 第一屏展示零装机名单,不展示 Top Skills / Top Operators;筛选 chip 必须显示人话,不得露 `window_start`/`window_end`/`src: non_catalog`。待处理线索 row 必须分模板,分组摘要用明文总数而非 `8/48`,主操作为查看图标 + 文字 `忽略`,不得用 `×` 忽略。按人视角操作员排行继承当前 `w/days` 与 `runtime/source`,不继承 skill 搜索词、Skill Top N、隐藏 0 使用或选中 skill;主排序使用当前窗口 `sessions_window`。SKILLS 统计域专用断点为桌面 `>1080px`、平板 `601px-1080px`、手机 `≤600px`,平板/手机主内容单列且页面根不得横向滚动,手机排行/最近记录/记录表用摘要行。 Skill 总览明细行整行可点打开抽屉且键盘可达,抽屉内显式按钮跳详情,并展示当前时间窗触发、上期变化、活跃者、装机数、14/30/90 趋势、runtime、使用操作员 Top、装备但未使用差集与最近 5 次;按人主榜与操作员详情 Skill 排行整行跳详情;最近记录表和无下钻目标的记录行不可点。时间列按浏览器本地时区展示 `first_seen`(本地今天内相对时间,昨天显示`昨天 HH:mm`,近 7 天显示星期+时刻,今年更早显示`MM-DD HH:mm`,跨年显示`YYYY-MM-DD HH:mm`,hover 显示完整本地绝对时间+时区;缺失 `first_seen` 时按 `Asia/Shanghai` 统计 `day` 显示今天/昨天/星期/MM-DD/YYYY-MM-DD,hover 保留原始日期)。
  Pods 卡片、活动流、Agent 详情和 Agents 明细表的步骤文案必须统一经 `frontend/src/lib/agentStep.ts` 的 `formatAgentStep` 展示。卡片/详情/Agents 明细优先使用可选 `pod_step` 派生字段，字段缺失才回退 `current_step`；活动流使用事件原始 `current_step`。未知非 MCP 工具保留 canonical 原文,未知 MCP 工具只按 `mcp__<server>__<tool>` 结构显示;不得把命令、路径、参数或工具对象内容带入看板。本规则不修改协议、shim、质量统计或活跃时长,命令级细分另立变更。
- 操作员详情 `/operator/:name` 只以 `w/wstart/wend/rt/src` 定义统计范围，来源总览的其它 query 只可放进安全 `from` 返回上下文，不得污染详情 API。页面只消费 `/api/operator/{name}.analysis` 的 used-only 同范围数据：单统计日显示 Top 5 + 其他 Skill 构成环形图，多日显示 Top 8 + 其他按 Skill 日趋势；旁侧紧凑排行分别限 5/8，主分析区下方保留不截断的完整 Skill 明细。历史单日 custom 的可见标题与 SVG 名称必须使用真实窗口标签，不得误标“今天/Today”；长窗只允许图表盒内部横滚，最近记录不可点。
- Agents 视图约束:顶部控制条固定为全部 Agent、按运行时长统计,只保留搜索、状态、时间窗(默认今天)与排序;操作员和运行终端不得作为筛选条件,底部明细必须显示操作员列但不得显示运行终端列,旧 `rank/rt/op` 只作 no-op 并从 URL 清理。时间窗变化标题必须从同一窗口 i18n label 派生。时间窗变化与稳定摘要必须合并为单一八卡网格(总运行时长、平均运行时长、活跃 Agent、Agent 总数、当前在线、本周运行时长、累计运行质量、待处理),不得另留第二摘要 frame;包括 `total_agents` 在内的窗口统计必须与当前 `q/status/signal` 使用同一可见集合。Agents 标记与样式类必须独立,不得依赖 `.skills-*` 展示类。每卡入口必须落到真实趋势/排行/明细/筛选动作并保留无关 URL 范围。问题线索使用紧凑事实条;桌面主分析区左 Agent 运行时长排行、右 Agent 运行时长趋势近等宽,`≤1080px` 单列。Agents 趋势直接消费 `resolveSkillsChartLayout`:单日正值按 Agent 时长显示同风格环形扇形图,多日短窗铺满按 Agent 分段的堆叠柱,长窗仅图内滚并优先定位最后一个非零日期,全窗时长为零时显示无轴 Empty;分组按运行时长保留 Top 8 + 其他,tooltip 展示各 Agent 时长并同时保留总人数/总时长,单日与逐日日期槽均使用 roving focus;切换时间窗必须重置焦点、tooltip 与滚动位置。Agent 明细必须为响应式表格,与顶部 `q/status/signal` 和 `w/wstart/wend` 使用同一服务端可见集合及窗口统计,质量明确为累计口径;桌面完整表格、平板仅表格盒内横滚、手机压缩为含操作员的摘要行,整行键盘可达下钻。当前/上一窗口只有在 `/api/agents` 明确标记完整时才可用于变化与分析,未来日期可返回零值但 current comparison 必须标记不可用,不得以部分重叠冒充完整窗口。custom 半填写和完整 query 切换必须保留真实控制条并只 skeleton 数据区;失败时不得在新 URL 下继续展示旧 payload。手机真实 DOM 顺序为控制摘要 → 问题线索 → Agent 明细 → 八卡 → 排行 → 趋势,页面根不得横向滚动。
- Agents 排行名称、进度条、运行时长与窗口元信息使用跨行稳定列轨道,同一断点所有进度条从同一水平位置起始;同名但不同身份的 Agent 必须稳定区分,不得跨身份合并时长;明细相对时间列必须明确标为“距上次活跃 / Time since last active”。
- Token Usage `/token-usage` 的全部可见筛选与排序使用 URL query `w/wstart/wend/g/kind/model/risk/topn/q/hz/sort/dir`,变化使用 replace,默认值无需冗余写入 URL;刷新、复制与历史导航必须恢复状态。`w=custom` 允许 `wstart/wend` 逐项保留,两端有效后才请求;详情抽屉、选中 KEY 与忽略风险保持临时 state,不得写 URL 或浏览器存储。
- Token Usage Sub2API 刷新必须使用进程级共享并发上限;冷启动允许当前金额先于对比/延迟/错误分阶段可见,complete 缓存到期继续展示旧完整数据并后台 single-flight 刷新,不得退回 partial。缓存必须有 24 小时和容量淘汰,刷新失败必须冷却;前端 syncing/refreshing 使用有界退避,不得固定高频下载完整 payload。
- 网站 head 图标 / social-preview(`favicon`、`apple-touch-icon`、PWA `manifest`、`og:image`、`twitter:image`、JSON-LD `publisher.logo`)一律用 `frontend/public/` 本地资源 + 部署域名绝对 URL(以 `<link rel="canonical">` 为准),**禁止直接引品牌主站 `https://tranfu.com/brand/...` 远端 URL**;图标位只能用 symbol 1:1 衍生资源(横向 lockup 4.2:1 缩到小尺寸会被裁切,JSON-LD `publisher.logo` 也用 symbol 1:1 因 Google 推荐 ≤3:1)。浏览器 favicon 候选使用官网同款版本化 `.ico`/PNG,不要把透明 `favicon.svg` 作为 `rel="icon"` 候选;`favicon.svg` 仅保留给 JSON-LD logo 等 1:1 symbol 场景。品牌资源源 <https://tranfu.com/brand/preview.html>。PWA `manifest.json` 的 `theme_color` 必须与静态默认 `<meta name="theme-color">` 一致;页面运行时可按实际主题更新当前文档 meta,不动态改写 manifest。
- 具体时间戳(`recv`/`last_seen`/`first_seen`)统一保存 **UTC instant**;默认日级统计窗口统一 `Asia/Shanghai`(活跃时长按上海日/周;90 天窗口;SKILLS `day`/`today`/`first_day`/`last_day` 均为上海统计日)。前端展示具体 ISO 时刻时按浏览器本地时区格式化,date-only 统计字段保持服务端统计日语义。
- **安全响应头 / CSP**:所有响应经 `server/security.py` 的 `_security_headers` 中间件注入 `nosniff` / `X-Frame-Options: DENY` / `Referrer-Policy` / 锁定本源的 CSP(`_CSP`),HTTPS 部署另发 HSTS;同一中间件负责 `/assets/*` 长缓存与 SPA HTML `no-cache`。前端**新接任何外部域名**(脚本、`fetch`/WebSocket、字体、图片、iframe)时,必须把该来源加进 `_CSP` 的对应指令(脚本→`script-src`、请求→`connect-src`、字体→`font-src`、图片→`img-src`),否则浏览器会静默拦截。能放同源就别引外部源;CSP 越窄越好。
- **管理接口认证**:管理钥匙与写侧 `TF_KEY` 均用常量时间比较(`_key_eq`);`/api/admin/*`、`/api/admin/export`、兼容 `DELETE /v1/events`、`/v1/enroll` 经 IP 限流 + 指数退避(`TF_ADMIN_RATE_*`/`TF_ADMIN_LOCK_*`,反代须开 `TF_TRUST_PROXY`);整库导出走 `POST` 且需 `confirm=EXPORT`。
- 核心 Agent 遥测不追踪 token / 成本；shim、事件/身份/会话数据模型与 Pods/Agents/SKILLS UI 不得加入相关字段。既有可选 `/token-usage` 只读镜像管理员配置的外部分发平台数据，不写回 Agent 遥测、不要求 shim 上报；Agent 遥测写凭证只有 `TF_KEY`,请求头 `X-TF-Key`。边界见 ADR-0002。
- 仓库 owner/库名统一 `tranfu-labs/tranfu-agents-app`;raw/clone/install 链接都指它。

## 修改前检查
1. 读 `docs/architecture/module-map.md` 确认模块边界与**禁止依赖**。
2. 读相关 `openspec/specs/<domain>/spec.md` 确认不违反业务规则;要改规则走 `openspec/changes/`。
3. 读 `docs/adr/` 看是否触碰已决约束(无 token 追踪、单容器、按身份合并卡片等)。

## 修改后检查
1. 服务端:`python -m py_compile server/*.py server/routes/*.py`;关键路径用 TestClient 自测(`/v1/events` 去重、`/api/state` 结构与卡片合并、`/api/skills`、`/api/skill/{name}`、`/api/operator/{name}` 聚合口径、`/install.sh`、`/shims/manifest` 与 `/shims/<f>` 可取、目录穿越被拒)。契约测试在 `tests/`(`pytest tests/`),CI(`.github/workflows/ci.yml`)在 PR 自动跑;改协议行为时同步加/改用例。**覆盖率门槛**(由 `add-server-app-test-baseline` 引入,`refactor-server-app-by-domain` 拓宽到 `server/**/*.py`):`python -m coverage run -m pytest && python -m coverage report --include='server/**/*.py'` —— 整体行覆盖必须 ≥ 95%,豁免行用 `# pragma: no cover` 标记(`.coveragerc` 见仓库根)。子模块边界守门见 `tests/test_module_boundary.py`,详细约定见 `server/AGENTS.md`。
2. 前端:`npm --prefix frontend run test:unit`;`npm --prefix frontend run build`;深/浅/系统主题与手机窄屏(≤600px)各看一眼。
3. shim:对 fake 环境跑 `tf_profile.py` / `tf_report.py --print` 验证 payload;`bash -n` 校验 sh。
4. 文档:涉及端口/链接/字段时同步 `DEPLOY/UPDATE/QUICKSTART/USAGE/PROTOCOL`、`docs/architecture/module-map.md` 与本文件;若影响 agent 自助安装,同步 `SKILL.md`。

## 禁止事项(硬约束)
- ❌ 不得把 token/费用带回 Agent 上报协议、shim、事件/身份/会话数据模型或核心 Pods/Agents/SKILLS UI；可选 `/token-usage` 只能只读展示外部分发平台已有数据，不得写回或扩成项目计费系统。
- ❌ 不得让 shim 在探测/上报失败时抛错或阻塞使用者 agent;不得默认上报 prompt/代码/输出/记忆(均为 opt-in)。
- ❌ 不得在 Claude Code 钩子里依赖 `$CLAUDE_SESSION_ID` 等环境变量取上下文——必须从 stdin 的事件 JSON 解析(见 ADR-0009)。
- ❌ 不得为看板引入外部数据库/消息队列/独立前端运行服务或运行期 node 依赖(保持单运行容器;前端只允许 Docker/CI 构建产物)。
- ❌ 不得把密钥写进仓库或文档正文(`TF_KEY` 仅存部署机 `.env` / 使用者 shell rc)。
- ❌ 不得绕过"按身份(operator + agent||runtime)合并卡片"的模型去按 session 散开展示。

## 线框图
默认生成 `docs/wireframes/`(字符图线框,对齐页面信息架构与版式)。本项目**有界面**(`frontend/` SPA),按 `docs/wireframes/AGENTS.md` 维护:每个真实路由在 `docs/wireframes/pages/` 对应一页(现覆盖 `/`·`/agents`·`/agent/:key`·`/skills`·`/skills/new`·`/skills/evidence`·`/skills/clues/:kind`·`/token-usage`·`/skill/:name`·`/operator/:name`),页面流转记在 `docs/wireframes/flow.md`;新增/改路由时同步增改对应页与流转图。(若项目转为无界面的工具/库/CLI/SDK,则删除整个 `docs/wireframes/` 目录与本节。)
