# Spec Delta: onboarding

## MODIFIED: 规则 14（每日 Skill 自动更新）
- `tf_skill_update.py` 优先使用 `tfs update --skills-only --check-only --json` 返回的 `outdated.path`；仅当旧版 `tfs <= 0.7.0` 省略 `path` 键时，才纯 JSON 读取本地 `~/.tfs/installed.json` 按规范化 `(name, runtime, scope)` 做严格唯一匹配（`len(matches) == 1`），绝不调用 `tfs installed --json` 或访问无关 `project`/Documents 路径；缺失、损坏、歧义或显式空 `path` 一律 `update_plan_failed`。
- 同本地日去重仅在当日干净成功（`last_success_local_day == local_day`）后生效；失败与 `completed_with_errors` 不阻断当日后续定时重试，并持久化 `last_error`/`last_failed_at` 供 `status --json` 查询；`already_attempted_today`/`busy`/`disabled` 不覆写持久化错误；干净成功后清除错误字段。
- `outdated` 计划为空时不创建空备份 run、不淘汰既有真实备份，仍原样调用 `tfs update --skills-only --json`。
- `_validate_plan_path()` 拒绝内部目录（`~/.tranfu`、`~/.tfs`）、系统根目录与非法 `name`；`rollback()` 强制校验 `backup` 匹配 `^items/\d{4}$`。
