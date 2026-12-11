# Tasks: antigravity-hooks-duration

- [x] `shims/tf_hook.py`：支持 Antigravity camelCase 载荷、`PreInvocation`、`PostToolUse`、`Stop(fullyIdle)`、子 Agent `rootConversationId`、protojson `{}` stdout 与心跳启停逻辑。
- [x] `shims/tf_hooks.py`：新增 `--target antigravity`，幂等管理 `~/.gemini/config/hooks.json` 的 `"tranfu-telemetry"` 命名钩子。
- [x] `install.sh`：自动识别 Antigravity runtime，增加 `--antigravity-hooks` 等参数与默认安装逻辑。
- [x] `shims/tf_profile.py` & `shims/wrapper/tf-doctor`：支持 `antigravity` 标签、版本、MCP、Skills 探测与 hooks 自检。
- [x] `frontend/src/lib/agentStep.ts`：补充 `antigravity` 常用工具中文/英文步骤文案。
- [x] 同步更新 `openspec/specs/onboarding/spec.md`、`docs/architecture/module-map.md`。
- [x] 补充单元测试并跑通全量 pytest + shim `py_compile` + 前端单测/构建。
- [x] 本机真实开启 Antigravity 新会话（覆盖子 Agent + 同步/后台等待脚本）完成端到端实测并核对时长与心跳回收。
- [x] 提交代码、推送分支并创建 PR。
