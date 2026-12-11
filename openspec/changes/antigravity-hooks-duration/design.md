# Design: antigravity-hooks-duration

## 1. 事件映射与 camelCase 载荷解析 (`shims/tf_hook.py`)

Antigravity hooks 通过 stdin 传入 camelCase protojson，stdout 也按严格 protojson 解析：

| Antigravity `hookEventName` | 条件 | 上报 `status` | 上报 `step` | `tf_heartbeat.py` 动作 |
|---|---|---|---|---|
| `SessionStart` | — | `started` | `session start`（附 `--profile`） | 无（等待首轮激活） |
| `PreInvocation` | — | `running` | `prompt` | `start`（启动/续期 heartbeat） |
| `PostToolUse` | — | `running` | `tool done: <toolCall.name>` | `start`（刷新 `activity_deadline`） |
| `Stop` | `terminationReason == "ERROR"` | `error` | `turn error` | `stop`（立即 drain） |
| `Stop` | `fullyIdle is False` 且非 `ERROR`/`USER_CANCELED` | `running` | `waiting for background tasks` | `start`（保持 heartbeat 运行以覆盖后台脚本等待时长） |
| `Stop` | `fullyIdle is True` 或缺省或 `USER_CANCELED` | `done` | `turn end` | `stop`（立即 drain） |

关键细节：
- **为什么 `Stop(fullyIdle=False)` 上报 `status="running"` 而非 `"waiting"`**：服务端 `board.py` 将 `status="waiting"` 计入人工介入等待（降低自治率 `auto`）；等待自身后台脚本或子 Agent 属于自治执行，应保持 `running` 以累加活跃时长且不误伤自治率。
- **为什么不接 `PreToolUse`**：实测 Antigravity 的 `PreToolUse` 是权限门禁，输出 `{}` 会影响工具执行，输出 `allow` 会绕过审批。仅挂载 `SessionStart`、`PreInvocation`、`PostToolUse`、`Stop` 即可零侵入覆盖完整轮次、工具、子 Agent 与后台脚本时长。
- **子 Agent 关联与并发时长**：每个子 Agent 拥有独立 `conversationId`，与主会话各自维护独立 heartbeat 状态文件并按 ADR-0025 逐 session 累加；若 `rootConversationId` 存在且不等于 `conversationId`，将其作为 `--parent` 上报以保留调用树关系。
- **protojson stdout**：仅当输入包含 `hookEventName`（Antigravity camelCase 载荷）时向 stdout 输出 `{}\n`；Claude Code / Codex / Hermes 仍保持空 stdout，零回归。
- **孤儿防护**：沿用 `tf_heartbeat.py` 的 `owner_pid`（自动沿 `sh` 爬升至 Antigravity `language_server`）+ 4 小时硬截止 + 服务端 terminal fence。

## 2. Hook 配置管理 (`shims/tf_hooks.py`)

新增 `--target antigravity`：
- 配置文件：`~/.gemini/config/hooks.json`
- 身份文件：`$HOME/.tranfu/tf_env.antigravity.sh`
- 顶层键：`"tranfu-telemetry"`（Antigravity 命名钩子结构），包含 `enabled: true` 以及：
  - `SessionStart` / `PreInvocation` / `Stop`：扁平 handler 列表 `[{"type": "command", "command": ..., "timeout": 10}]`
  - `PostToolUse`：带 matcher 的分组列表 `[{"matcher": "*", "hooks": [{"type": "command", "command": ..., "timeout": 10}]}]`
- 幂等性：保留其它用户自定义顶层命名钩子；重装自动补齐缺失事件、去重、升级旧命令并确保 `enabled: true`；卸载仅移除 TRANFU handler/条目；写前生成 `*.tranfu.bak.*` 并支持 `restore`。

## 3. 安装器、档案与自检

- `install.sh`：
  - `_detect_runtime()` 检测 `ANTIGRAVITY_AGENT` / `ANTIGRAVITY_CONVERSATION_ID` / `ANTIGRAVITY_APP_DATA_DIR` → `antigravity`。
  - 新增 `--install-antigravity-hooks` / `--no-antigravity-hooks` / `--antigravity-hooks` / `--antigravity-settings`，`--runtime antigravity` 默认安装 hooks。
- `shims/tf_profile.py`：
  - `RT_LABEL["antigravity"] = "Antigravity"`；
  - `detect_version("antigravity")` 优先读 `ANTIGRAVITY_LS_VERSION`；
  - `detect_mcp` 补充 `~/.gemini/config/mcp_config.json`；
  - `_skill_sources` 为 `antigravity` 补充 `~/.gemini/config/skills`、`~/.agents/skills`、`<cwd>/.agents/skills`。
- `shims/wrapper/tf-doctor`：`check_hooks` 支持 `antigravity` / `agy`。
- `frontend/src/lib/agentStep.ts`：补充 `ANTIGRAVITY_STEP_ACTIONS` 常用工具文案。

## 4. 验证方案

1. 单元测试：
   - `tests/test_hook.py`：覆盖 Antigravity `SessionStart` / `PreInvocation` / `PostToolUse` / `Stop(fullyIdle=False)` / `Stop(fullyIdle=True)` / `Stop(ERROR)` / `Stop(USER_CANCELED)` / 子 Agent `rootConversationId` / stdout `{}`。
   - `tests/test_hooks.py`：覆盖 `--target antigravity` 的 `install` / 幂等 / 保留第三方命名钩子 / `status` / `uninstall` / `restore`。
   - `tests/test_turn_heartbeat.py`：覆盖 `PreInvocation`、`PostToolUse`、`Stop(fullyIdle=False)` 保持心跳与 `Stop(fullyIdle=True)` 停止心跳。
   - `tests/test_profile.py` & `tests/test_doctor.py`：覆盖 Antigravity profile 与 doctor 检查。
2. 本机真实端到端实测：
   - 起本地测试 collector（SQLite 临时库）+ 配置临时 `tf_env.antigravity.sh` 指向本地 collector，安装 `~/.gemini/config/hooks.json`。
   - 通过 Antigravity `ConversationService` 开启全新会话，执行：
     - 派生子 Agent（`invoke_subagent`）执行任务；
     - 执行同步长脚本 + 后台异步等待脚本（`run_command` 设短 `WaitMsBeforeAsync` 并结束轮次等待唤醒，跨越至少 1 个心跳周期，测试期可设短 `TF_HEARTBEAT_INTERVAL_SECONDS=5`）。
   - 验证本地 collector `/api/state` 与 `/api/agents?w=today`：
     - 主会话与子 Agent 均正确上报事件并关联 `--parent`；
     - 等待脚本期间收到 `waiting for background tasks` 与 `turn heartbeat`，活跃时长准确覆盖脚本等待时间；
     - 会话全部完成后主/子会话均进入 `done` 且 `~/.tranfu/heartbeats/` 中对应状态均为 `stop_requested=True`（无孤儿 daemon 泄漏）。
   - 实测结束后清理临时会话与测试配置（恢复用户原环境）。
