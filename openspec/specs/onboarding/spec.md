# 规格:onboarding(安装与接入域)

事实来源:`install.sh`、`server/routes/onboarding.py`(`/install.sh` / `/shims/{path}` / `/shims/manifest` / `/llms.txt` / `/robots.txt` / `/healthz` / SPA 路由)、`server/shim.py`(`_build_shim_manifest` / `_SHIM_MANIFEST` — 内容版本与文件清单)、`shims/*`、`QUICKSTART.md` / `USAGE.md`。

## 规则(MUST)
1. 安装一律从**看板域名**:`curl -fsSL $SERVER/install.sh | bash -s -- --server $SERVER --key K --operator OP --runtime RT [--agent A --role R --about .. --tips ..]`。
   不依赖代码库是否公开(见 ADR-0007)。
2. `install.sh`:优先按 `${SERVER%/}/shims/manifest` 全量下载 shim 目标文件,校验 sha256 后写入
   `~/.tranfu/manifest.json`;将 `TF_SERVER/TF_KEY/TF_OPERATOR` 及提供的
   `TF_RUNTIME/TF_AGENT/TF_ROLE/TF_ABOUT/TF_TIPS/TF_AUTO_UPDATE` 写入 shell rc;并把 `~/.tranfu` 加入 PATH。
   若全量安装失败,不得写入假的本地 manifest 版本基线。
3. **装完即注册**:安装末尾发送一条 `started --profile` 事件,使看板立刻出现卡且详情有内容。
4. 服务端 `/shims/{path}` 仅提供 `shims/` 目录内文件,且拒绝目录穿越;`/install.sh` 提供仓库 `install.sh`;
   `/shims/manifest` 提供当前 shim 文件清单、安装目标、sha256 与内容版本。
5. 接入路径并存:`tf-run`(任意 CLI)、Claude Code / Codex / Antigravity 钩子(`tf_hook.py` + `tf_hooks.py`,见 ADR-0009/0010)、
   Hermes shell hooks(`tf-hermes-hook.sh` + `tf_hook.py`)、MCP reporter(桌面/黑盒)。
6. **hooks 安装必须幂等且可回退**:`--runtime claude-code` 默认维护 `~/.claude/settings.json`;
   `--runtime codex` 默认维护 `~/.codex/hooks.json`;`--runtime antigravity` 默认维护 `~/.gemini/config/hooks.json` 的 `"tranfu-telemetry"` 命名钩子(`SessionStart` / `PreInvocation` / `PostToolUse` / `Stop`,不接权限门禁 `PreToolUse`,按 protojson 输出 `{}`);检测到本机存在 Antigravity(`~/.gemini/antigravity*` 或 `~/.gemini/config/config.json`)时,`install.sh` 与 `tf_selfupdate.py` 在未设 `TF_ANTIGRAVITY_HOOKS=0` / `--no-antigravity-hooks` 时自动生成隔离的 `tf_env.antigravity.sh`(不继承其它 agent 的 `TF_AGENT`/`TF_ROLE`/`TF_MODELS`)并幂等安装 hooks;重复安装不重复追加,卸载只移除 TRANFU hook,写入前生成
   `*.tranfu.bak.*` 备份,且不得把 `TF_KEY` 写进 hooks JSON。Hermes 使用 `~/.hermes/config.yaml` 的 shell hooks,
   安装器提供配置片段,hook wrapper 从 `~/.tranfu/tf_env.hermes.sh` 读取身份与密钥。
7. **同一 agent 始终用同一套 `operator/runtime/agent`**;漏掉 `--agent` 会退化为按 runtime 显示(产生独立卡)。
8. **自更新安全边界**:`tf_selfupdate.py` 在 hook 事件
   `SessionStart` / `on_session_start` / `UserPromptSubmit` / `Stop` / `SessionEnd`
   触发后台静默更新(实际拉取频率受 `~/.tranfu/.selfupdate.json` 的 1 小时节流约束,所有触发点共享一个窗口);
   `PreToolUse` 不触发(频率过高,无收益)。
   必须先下载到 staging,校验 sha256,`.py` 通过 `py_compile`,全部通过后才替换正式文件;失败静默且保留旧文件。
   本地 manifest 与服务端版本一致但目标文件缺失或哈希不符时,必须补齐该文件。`TF_AUTO_UPDATE=0` 完全关闭。
9. Claude Code / Codex / Hermes 的新 shim 在下一次 hook 触发时生效。
   **OpenClaw 在 `session_start` 中 fire-and-forget spawn `python3 ~/.tranfu/tf_selfupdate.py`,
   shim 文件被刷新**;JS 常驻代码本身的生效仍需重启 OpenClaw(`SIGUSR1` 只重读 manifest 的版本号显示)。
10. **Hermes 钩子链路落盘常态结构化诊断日志**。`shims/tf_hook.py` 在 `_run_report()` 内部、
    `subprocess.run` 结束后必须为每条 **Hermes 事件**(`hook_event_name ∈ {on_session_start,
    pre_llm_call, pre_tool_call, post_tool_call, post_llm_call, on_session_end}`)追加一行 NDJSON 到
    `~/.tranfu/logs/hermes-hook.ndjson`,字段固定为 `{ts, ev, tool, sid, skill, argv_tail, rc, err}`
    (类型 / 上限见 ADR-0022),并满足:
    - **守门**:事件不在上述集合内时不写入(Claude/Codex 同一份 hook 经过时不落盘);
      `TF_HOOK_DEBUG=0` 时不写入(逃逸口)。
    - **隐私**:禁写 `tool_input` 非 `name` 字段、stdin 全文、shell 命令文本;`sid` 取前 8 字符脱敏。
      隐私边界与 PROTOCOL.md §5"只名不内容"原则一致(本地一档同样严格)。
    - **轮转**:写入前若 `~/.tranfu/logs/hermes-hook.ndjson` 大小 ≥ `5 * 1024 * 1024`(5MB),
      必须 `os.rename` 为 `~/.tranfu/logs/hermes-hook.ndjson.1`(覆盖既有备份),然后新建 current。
      **总磁盘占用上限 10MB**。
    - **不阻塞主线**:任何 IO / 文件系统失败必须静默(`try/except Exception: pass`),
      不得影响 `tf_report.py` 的调用与上报。
    - **并发安全**:`O_APPEND` 模式 append、`os.rename` 作为原子 rotate,不引入 fcntl 锁。
      每行硬控 < 400B,远低于 `PIPE_BUF` 4096B 原子阈。
    - **不日志化自更新子进程**:`_spawn_selfupdate()` 是 detached 长进程,不接入本日志
      (避免抓 returncode 阻塞 hook 热路径)。
    - 与 `~/.tranfu/logs/hook-payload.jsonl`(`TF_DEBUG_HOOK=1` 按需 raw stdin dump,
      由 ingest 域 spec 规定)互补共存:两者写入点独立、文件路径不同、守门条件不同,
      各自失败不影响对方与上报主线。
11. **Codex Hook 信任健康守护**:Codex 安装必须提供 stdlib-only `tf_codex_hook_guard.py`,以 Codex
    app-server `hooks/list` 返回的 `currentHash / trustStatus / enabled` 为运行时事实。仅当当前 handler hash
    与 `[hooks.state]` 已持久化 trusted hash 按事件构成完整、唯一且内容不变的 group 排列时,才允许自动
    重排 `~/.codex/hooks.json`;修复必须移动完整 group,保留 matcher、第三方字段与 group 内 handler 顺序,
    写前生成 `*.tranfu-guard.bak.*` 备份,原子替换,写后再次确认受影响 TRANFU handler 全部
    `trusted + enabled`,否则原子回滚。守护绝不得写 Codex trusted hash、批准新内容或用重装冒充纯换序修复;
    新增/删除/重复/缺失/无法唯一映射的 hash 与未知结构均不得自动修改。
    macOS Codex Hook 安装/卸载必须同步幂等安装/卸载 managed
    `~/Library/LaunchAgents/com.tranfu.codex-hook-guard.plist`,以 `RunAtLoad`、`WatchPaths` 监听
    `~/.codex/hooks.json` 并用 `StartInterval=300` 兜底。需要用户重新信任的异常按 fingerprint 去重通知打开
    Codex `/hooks`;恢复健康后清除旧 fingerprint。Codex 命令不存在、`hooks/list` 不支持/超时/坏响应时只记
    本地诊断状态,不改文件、不通知。非 macOS 静默跳过 LaunchAgent,保留手动 `check --json`。
    `tf_selfupdate.py` 必须在远端 manifest 节流判断之前 best-effort 补齐 Codex LaunchAgent,使仍有 Hook
    执行入口的既有安装在获得新 shim 后下一次事件自动完成守护安装;升级前已完全不执行 Hook 的旧安装没有
    自举入口,文档必须要求重跑安装器一次(见 ADR-0024)。
12. 服务端根静态 icon 文件与看板 head 引用的同源主题初始化脚本 `/theme-init.js` 必须从构建后的
    `frontend/dist` 根目录提供,并走白名单与路径穿越保护。
    TRANFU//AGENTS head/manifest 引用到的浏览器与 PWA icon 文件包括未版本化兼容文件与版本化实体文件;
    带点静态路径不得落入 SPA fallback。
13. **turn heartbeat shim 的生命周期必须按 session 隔离。** `UserPromptSubmit` / `PreToolUse` / `PreInvocation` / `PostToolUse` 触发
    start/touch,`Stop` / `SessionEnd` 只写目标 session 的 drain 标记并立即返回(Antigravity `Stop` 携带 `fullyIdle=false` 且非 `ERROR`/`USER_CANCELED` 时保持 `running` 与心跳活跃以覆盖后台脚本/异步任务等待时长,直至 `fullyIdle=true` 再停止),不等待 daemon ack、网络
    请求或秒级退出;daemon 以不超过 250ms 的控制轮询停止后续 heartbeat。重复 start 只能保留一个 daemon,
    不同 session 可并发。daemon 每轮可靠检查宿主 PID 及启动身份时自续租;仅在宿主检查不可用时 TTL 才
    作为绝对孤儿兜底。宿主明确消失或 TTL 到期时发送一次 `idle` 后退出并清理状态,不发送 `error`。
    所有进程、信号、文件、网络失败必须静默且不得阻塞宿主 agent。
14. **每日 Skill 自动更新必须与 tfs 分层。** stdlib-only `tf_skill_update.py` 只负责用户级调度、更新前备份、
    有界状态与显式整轮回滚。runner 先调用 `tfs update --skills-only --check-only --json`,只取
    `status=outdated` 的计划项,优先使用其绝对 `path`,不按 scope/runtime 过滤;仅当旧版 `tfs <= 0.7.0`
    省略 `path` 键时,才纯 JSON 读取本地 `~/.tfs/installed.json` 按规范化 `(name, runtime, scope)` 做严格唯一匹配
    (`len(matches) == 1`,绝不调用 `tfs installed --json` 或访问无关 `project`/Documents 路径,`tfs 0.5.0` 缺省
    `scope` 按 `user` 匹配并在存在同键 `profile` 项时 fail-closed)。所有计划目标和 `~/.tfs/installed.json`
    备份成功后,只调用 `tfs update --skills-only --json`,不得添加 scope/runtime/self/force/ack-deletions 参数。
    `outdated` 计划为空时不创建空备份 run、不淘汰既有真实备份,仍原样调用 `tfs update --skills-only --json`。
    任一 outdated 项显式空 path、无法唯一匹配或计划 JSON 无效时必须停止(`update_plan_failed`),黑名单/越界 path
    在备份校验阶段阻断(`backup_failed`),两者均阻断在正式 update 前且不得回退 `tfs installed --json` 全量枚举。
    备份中途失败必须清理未完成目录,不得留下孤儿 `complete: false` 目录;`_prune_backups()` 同步清理超过锁过期阈值的残留未完成目录。
    当日去重仅在当日干净成功(`last_success_local_day == local_day`)后生效;失败或 `completed_with_errors` 不阻断
    同日后续定时重试,持久化 `last_error`/`last_error_detail`/`last_failed_at`(部分失败另附有界 `failed_skills`)并在
    `status --json` 暴露;`rollback_failed` 同样更新 `last_error`/`last_error_detail`/`last_failed_at` 避免旧错误遮蔽新回滚失败;
    `already_attempted_today`/`busy`/`disabled` 不覆写持久化错误,干净成功后清除全部错误字段。
    scope、runtime、版本、hash、本地修改、远端状态与更新资格均由 tfs 决定,runner 不得复制或二次裁决。
    备份默认保留 `~/.tranfu/skill-backups/` 下最近 3 个完整 run,rollback 只能由用户显式触发且强制校验备份项路径为
    `items/\d{4}`。路径校验必须拒绝内部目录(`~/.tranfu`、`~/.tfs`)、系统根目录与非法 `name`。
    macOS 使用 managed LaunchAgent,Linux 使用 managed systemd user timer;同一 OS 用户最多一个任务。
    新安装默认启用,以 `TF_SKILL_AUTO_UPDATE=0` 重跑安装器或传 `--no-auto-update-skills` 可关闭;旧客户端通过一次 Hook 下载
    新 runner/selfupdate,下一次 Hook 在远端节流前 ensure schedule。任何 tfs/plan/备份/update/schedule
    失败不得影响 Hook、TRANFU 上报或 agent,更新结果不得进入 Agent 遥测或看板。所有 tfs 子进程必须只在
    自己的环境中把 tfs 入口 bin 目录前置到 PATH,使 NVM 等 `#!/usr/bin/env node` 能解析同目录 node;
    version/plan/update 复用该入口,不得加载 `.zshrc` / `.bashrc` 或改变其它子进程环境。

- 支持 `runtime=dsh`(DeepSeek Harness)。DSH 以进程内插件而非 stdin hook 接入:`shims/dsh/` 的薄壳 bundle
  只订阅事件并 detached 调用 `~/.tranfu/tf_dsh_event.py`,事件映射与 Skill 识别必须位于 Python 分发器,
  不得写在需重启才生效的 JS 壳内。
- 壳与分发器全程静默:不得抛错、不得阻塞 DSH、不得改写 DSH 的工具/请求决策;waterfall 监听器必须 `next()`。
- session id 必须取自事件对象(`agent.session.id` / `session.id`),不得依赖环境变量。
- 壳只传递事件名、tool 名、session id、skill 名;不得传 prompt、messages、工具参数或输出。
- 检测到 DSH 家目录(`$DSH_HOME` 或 `~/.dsh` 下存在 `profiles/`)时,安装与自更新必须默认自动安装插件壳,无需用户确认。
- 安装必须且只能通过官方 CLI `dsh plugin --profile <name> add link:<~/.tranfu/dsh-plugin>`,
  不得手写 profile 的 `package.json`、`cordis.patch.yml` 或 lockfile;重复执行必须幂等。
- 找不到 DSH 家目录、`dsh` 可执行文件、可用 profile,或 CLI 失败时必须静默跳过,不影响 install.sh 其余步骤、hook 与上报。
- `TF_DSH_PLUGIN=0` 必须关闭 DSH 插件的安装与升级;`TF_AUTO_UPDATE=0` 必须关闭文件自更新(沿用)。
- DSH 壳或分发器随 `/shims/manifest` 更新:Python 分发器更新在下一次事件生效;壳 JS 更新需重启 DSH 生效。
- 壳与分发器通过 `protocol` 版本协商:未知 protocol 或未知事件必须静默忽略。
- 身份使用 `tf_env.dsh.sh`,不得读取共享 `tf_env.sh`。

## 可验证行为
- `curl $SERVER/install.sh` 出脚本;`curl $SERVER/shims/manifest` 出当前版本清单;`curl $SERVER/shims/tf_hook.py` / `curl $SERVER/shims/tf_hooks.py` 出文件;
  `curl $SERVER/shims/../server/app.py` 返回 404。
- `curl -I $SERVER/favicon-20260626.ico` 返回 200 且为 `image/x-icon`;
  `curl -I $SERVER/favicon-32x32-20260530.png`、`/favicon-16x16-20260530.png`、
  `/apple-touch-icon-20260530.png`、`/android-chrome-192x192-20260530.png`、
  `/android-chrome-512x512-20260530.png` 返回 200 且为 `image/png`;
  未被白名单允许的带点根路径返回 404,不落入 SPA 深链 fallback。
- `GET` / `HEAD` `/theme-init.js` 返回 200,content-type 为 JavaScript。
- 跑完安装命令后,`/api/state` 出现该身份卡片且含 profile(role/IM 等)。
- `TF_AUTO_UPDATE=0` 时,`SessionStart` / `UserPromptSubmit` / `Stop` / `SessionEnd` 任一事件都不启动更新;
  服务端不可达或坏包时旧 shim 保留。
- 一小时内多次触发自更新,只有第一次会真正请求 `/shims/manifest`,其余被 `.selfupdate.json` 节流跳过。
- OpenClaw `session_start` 后,若 `~/.tranfu/manifest.json` 与服务端不一致,会在 ≤ 1h 内被刷新。
- `install.sh` 全量 manifest 安装成功后,manifest 中所有 target 都存在于 `~/.tranfu/`;安装失败时不写入 `manifest.json`。
- 本地 manifest 版本与服务端一致但某 target 缺失 → 自更新器下载并补齐该 target。
- Hermes `pre_tool_call` + `tool_name=skill_view` + `tool_input.name="plan"` payload 经 stdin 喂 `tf_hook.py`
  → `~/.tranfu/logs/hermes-hook.ndjson` 末尾追加一行,`json.loads` 后 `ev=="pre_tool_call"` 且
  `tool=="skill_view"` 且 `skill=="plan"` 且 `argv_tail` 末尾含 `"--skill plan"` 且 `rc==0`。
- Hermes `pre_tool_call` + `tool_name=terminal` payload → 日志一行 `skill==""`、`tool=="terminal"`、
  `argv_tail` 不含 `--skill`(证明"识别失败"在日志里看得见)。
- Hermes `pre_tool_call` + `tool_input={"name":"x","command":"rm -rf /","secret":"k"}`
  → 日志一行 `skill=="x"`,**不含** `"rm -rf /"` 也不含 `"k"`。
- Hermes 任意事件 + 环境 `TF_HOOK_DEBUG=0` → 日志不追加。
- Claude `PreToolUse` / Codex 任意 CamelCase 事件 → `hermes-hook.ndjson` 不追加(`HERMES_EVENTS` 守门)。
- `LOG_MAX` 缩到测试值 + 连写若干条 → `hermes-hook.ndjson.1` 文件存在 + 文件大小 ≥ 阈值 + current 文件大小 < 阈值。
- `~/.tranfu/logs/` 父目录设为只读 → `_run_report()` 仍正常调起 `tf_report.py`,无异常向 stderr 泄漏。
- 4 进程并发各写 100 条 → 文件总行数恰好 400 且每行可独立 `json.loads`(`O_APPEND` 原子性回归)。
- 真机 Hermes 会话执行某 skill → 日志末尾出对应 `tool=="skill_view"` 行 ↔ 远端 `tf.db.skill_uses` 出对应
  `(session_id, skill)` 行,**形成端到端诊断闭环**。
- CodeIsland 与 TRANFU 两个已信任 Codex Hook group 仅交换顺序 → 守护生成备份、重排完整 group,
  写后 `hooks/list` 中 TRANFU 为 `trusted + enabled`,且第三方 matcher/字段/内容不变。
- Codex Hook 出现 trusted state 中不存在的新 hash、缺失/重复 hash 或无法唯一映射 → `hooks.json` 与
  `config.toml` 均不变,相同异常 fingerprint 只通知一次打开 `/hooks`;恢复健康后未来异常可再次通知。
- 重排写后复查仍不健康 → 原子恢复备份,不留下半修复配置。
- 重复安装 Codex Hook → 只有一个 managed LaunchAgent;重复 ensure 且 plist 未变、服务已加载时不得
  bootstrap/kickstart。卸载只删除该 managed plist,不删除用户 Hook、信任记录或第三方配置。
- 本机已有新守护但 `.selfupdate.json` 仍处于一小时节流窗口 → 下一次 Codex 自更新进程补齐 LaunchAgent,
  且不发起新的 manifest 网络请求。
- fake tfs 观察到 runner 先调用 `update --skills-only --check-only --json`,只备份 `outdated.path` 后才调用一次
  `update --skills-only --json`;计划混合 scope/runtime 时 runner 不自行筛选,update argv 不含其它业务参数。
- check-only 计划不含 Documents project 或将其标为非 outdated → runner 不访问该路径;旧版 tfs 省略 `path` 时只读本地
  `~/.tfs/installed.json` 按 `(name, runtime, scope)` 唯一匹配,不调用 `tfs installed --json`,不访问无关 project 路径;
  registry 缺失/损坏/歧义或显式空 `path` → `update_plan_failed`,正式 update 未调用。
- 当日首次运行失败或 `completed_with_errors` → 持久化 `last_error`、`last_error_detail`、`last_failed_at`(部分失败含 `failed_skills`)且不写 `last_success_local_day`,
  同日后续定时调度自动重试;`busy`/`disabled`/`already_attempted_today` 不覆写持久化错误;`rollback_failed` 更新 `last_error` 与 `last_error_detail`;干净成功后清除错误字段并
  开启当日去重;`status --json` 暴露 `last_error`、`last_error_detail`、`last_failed_at` 与 `failed_skills`。
- `outdated` 计划为空时的 `noop` 运行不创建空备份目录、不淘汰既有真实备份 run,仍原样执行 `tfs update --skills-only --json`。
- 任一现有目标备份失败 → update 未调用;update 成功/失败/坏 JSON/超时后 backup run 均保留且不自动 rollback。
- 创建第 4 个完整 backup run → 只删除最旧 managed run;显式 rollback 可恢复选定 run 的目标和 tfs registry。
- 两次安装或两个 runtime 先后接入 → macOS 只有一个 managed LaunchAgent,Linux 只有一组 managed user units;
  `TF_SKILL_AUTO_UPDATE=0` / `--no-auto-update-skills` 后 schedule 消失但 Skill、备份、registry、Hook 均保留。
- 极简 PATH 不含 NVM bin + tfs 使用 `#!/usr/bin/env node` + 同目录存在 node → version、plan、update
  三类调用均成功;去掉同目录 node 时保持 best-effort 失败且不影响 Hook 或 agent。
- 无 DSH 家目录 → 安装/ensure 不调用任何子进程,退出码 0。
- 有 DSH 家目录、profile 未装插件 → 调用一次 `dsh plugin --profile <name> add link:...`。
- profile 已装且壳版本一致 → 不调用 CLI。
- `dsh` 找不到或 CLI 非零退出 → 静默,不抛错。
- `session/created` → `started`;`turn/start` → `running`;`turn/end` → `done`;`session/disposed` → `done`。
- tool 名属 `skill` / `skill_view` 的 `tools/pre-execute` → 上报 `--skill <名>`;`TF_REPORT_SKILLS=0` 时不上报。
- 未知 protocol / 未知事件 → 不上报,退出码 0。
- 服务端 manifest 含 `dsh/*` 条目且 `target` 不越界;修改 `tf_dsh_event.py` 后本机在下一次事件前自动更新。
