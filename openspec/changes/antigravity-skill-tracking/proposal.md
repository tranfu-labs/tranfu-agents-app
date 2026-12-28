# Proposal: antigravity-skill-tracking

## 背景

`tranfu-agents-app` 已完成 Google Antigravity 的生命周期钩子接入（`SessionStart` / `PreInvocation` / `PostToolUse` / `Stop`）及装机档案基础探测，但尚未采集 Antigravity 会话中的 Skill 使用态（`skill_mode=used`），导致 SKILLS 看板无法统计 Antigravity 侧的 Skill 触发与采纳情况。

与 Claude Code（`Skill` 工具 + transcript 斜杠命令）和 Hermes（`skill_view` 工具）不同，Antigravity 没有专用 Skill 工具，其渐进式披露机制通过读取目标 Skill 的 `SKILL.md`（使用 `read_file` / `view_file` 或 `run_command`）来激活 Skill。

## 目标

1. 在 `shims/tf_hook.py` 的 Antigravity `PostToolUse` 链路中实时识别对已安装 Skill 的 `SKILL.md` 读取（支持 `read_file`、`view_file` 与 `run_command`），零额外请求顺带通过 `--skill` 上报。
2. 明确路径白名单与排除规则：覆盖全局配置、用户共享、已装插件及工作区（含 worktree）Skill 目录；**不统计** Antigravity 内置 Skill（`builtin/skills/`）、归档目录（`.archive/`）、普通仓库散落 `SKILL.md`、编辑/写入操作及执行失败的调用。
3. 补齐 `shims/tf_profile.py` 的 Antigravity 插件与工作区别名目录扫描，使装机态与使用态口径一致；补齐 `frontend/src/lib/utils.ts` 的 `Antigravity` 运行时展示名。
4. 通过单元测试与本地测试 collector 实测验证端到端闭环。

## 非目标

- 不接入 Antigravity `PreToolUse`（保持零侵入权限门禁）。
- 不新增 transcript 离线扫盘或批量历史回填。
- 不上报任何文件路径、命令正文或文件内容，严格只上报 Skill slug。
