# Proposal: antigravity-hooks-duration

## 背景

Google Antigravity (AGY) 现已提供用户级生命周期钩子 `~/.gemini/config/hooks.json`（支持 `SessionStart`、`PreInvocation`、`PostToolUse`、`Stop` 等事件），但 `tranfu-agents-app` 目前只支持 Claude Code、Codex、Hermes、OpenClaw 和 DSH，尚未接入 Antigravity。

同时，Antigravity 在以下两类真实工作流中有独特的生命周期特征：
1. **子 Agent（`invoke_subagent`）**：每个子 Agent 作为独立会话运行，有自己的 `conversationId`（以及指向根会话的 `rootConversationId`），并会触发独立的 `SessionStart` / `PreInvocation` / `PostToolUse` / `Stop` 事件。
2. **等待后台脚本 / 异步任务**：主会话调用后台脚本（如 `run_command` 超过 `WaitMsBeforeAsync` 转后台）或派生子 Agent 后结束当前轮次等待唤醒时，`Stop` 事件会携带 `fullyIdle: false`；待后台任务全部结束并唤醒完成最后回复时，`Stop` 才会携带 `fullyIdle: true`。若在 `fullyIdle: false` 时过早停止 turn heartbeat 并上报 `done`，等待脚本期间的时长会被漏计。

## 目标

1. 让 `shims/tf_hook.py` 原生解析 Google Antigravity 的 camelCase hook 载荷（`hookEventName`、`conversationId`、`rootConversationId`、`toolCall`、`fullyIdle`、`terminationReason`），正确维护 `tf_heartbeat.py` 生命周期，并按 protojson 契约输出 `{}`。
2. 让 `shims/tf_hooks.py` 支持 `--target antigravity`，幂等管理 `~/.gemini/config/hooks.json` 中的 `"tranfu-telemetry"` 命名钩子（含 `status` / `install` / `uninstall` / `restore` 与备份），不破坏用户其它命名钩子。
3. 更新 `install.sh`、`shims/tf_profile.py`、`shims/wrapper/tf-doctor`、`frontend/src/lib/agentStep.ts`，实现自动识别 `antigravity` runtime、自动安装/体检 hooks、探测版本/MCP/Skills 与人类可读步骤文案。
4. 通过单元测试 + 本机真实新建 Antigravity 会话（覆盖子 Agent + 同步/后台等待脚本）验证时长统计准确且无孤儿心跳泄漏。

## 非目标

- 不接入 Antigravity `PreToolUse`（`PreToolUse` 是工具权限审批闸门，遥测 hook 不应干预权限决策）。
- 不新增外部依赖，不修改服务端时长计算口径（沿用 ADR-0025 逐 session 累加与既有 4 小时 synthetic heartbeat 上界）。
