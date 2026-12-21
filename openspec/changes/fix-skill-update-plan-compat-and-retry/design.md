# 设计：fix-skill-update-plan-compat-and-retry

## 1. 旧版 `tfs <= 0.7.0` 计划项 `path` 回退
- `_update_plan(tfs_bin)` 先调用 `tfs update --skills-only --check-only --json`。
- 对每条 `status == "outdated"` 项：
  - 若 `"path"` 键存在：必须是非空字符串，绝不用本地 registry 覆盖显式（哪怕非法/空）的 `path`。
  - 仅当 `"path"` 键缺失时：惰性读取本地 `TFS_REGISTRY`（`~/.tfs/installed.json`），校验 `version == 1` 且 `entries` 为 `list`；纯 JSON 解析，不 `stat` 或访问任何无关条目路径。
  - `_normalize_scope()` 统一对象与字符串写法：
    - `"user"` / `{"kind": "user"}` → `("user", "")`
    - `"project"` / `{"kind": "project"}` → `("project", "")`
    - `"profile:<n>"` / `{"kind": "profile", "name": "<n>"}` → `("profile", "<n>")`
  - 兼容 `tfs 0.5.0` 省略 `scope`：`tfs 0.5.0` 仅扫描 `user` scope，缺省 `scope` 按 `("user", "")` 匹配（自动忽略无关 `project` 条目）；但若同一 `(name, runtime)` 在 registry 中存在任意 `profile` 条目则 fail-closed。
  - 严格要求 `len(matches) == 1` 且 `path` 为非空字符串，否则抛出 `update_plan_failed`，不进入备份或 `tfs update`。

## 2. 当日重试与错误保留状态机
- `skill-update-state.json` 新增粘滞字段：`last_success_local_day`、`last_error`、`last_error_detail`（有界 240 字符）、`last_failed_at`、`failed_skills`（最多 10 项）。
- `_succeeded_today(previous, local_day)`：
  - 优先判定 `previous.get("last_success_local_day") == local_day`。
  - 向后兼容升级前旧状态文件：仅当缺少 `last_success_local_day` 且 `last_attempt_local_day == local_day`、`status in {"updated", "noop"}` 且无 `error`/`last_error` 时视为当日已成功。
- 结局语义：
  - 干净成功（`updated` 或 `summary["failed"] == 0` 的 `noop`）：写 `last_success_at` 与 `last_success_local_day = local_day`，清除 `last_error` / `last_error_detail` / `last_failed_at` / `failed_skills`。
  - 硬失败（`tfs_not_found`、`update_plan_failed`、`backup_failed`、`update_failed`、`update_bad_json`）与部分失败（`completed_with_errors` → `last_error="partial_update_failed"` + `failed_skills`）：不更新 `last_success_local_day` 与 `last_success_at`，持久化 `last_error`、`last_error_detail`（解析 `tfs` stderr/stdout JSON 错误、超时、计划校验原因或失败 skill 摘要）与 `last_failed_at`，允许同日后续定时任务重试。
  - `rollback_failed` 同步更新 `last_error="rollback_failed"`、`last_error_detail` 与 `last_failed_at`，防止旧更新错误在 `status --json` 中遮蔽最新回滚失败。
  - 瞬态/跳过（`already_attempted_today`、`busy`、`disabled`）：以 `persist=False` 返回包含粘滞诊断字段的载荷，不覆写 `STATE_PATH`。
- `schedule_status()`（`status --json`）新增输出 `last_error`、`last_error_detail`、`last_failed_at` 与 `failed_skills`。

## 3. 空计划备份保留、孤儿清理与路径安全加固
- 当 `items == []` 时跳过 `_snapshot_plan([])` 与 `_prune_backups()`，保留最近 3 个真实备份 run 与既有 `backup_run`，仍原样调用 `tfs update --skills-only --json`。
- `_snapshot_plan()` 失败时在 `except` 分支清理未完成的 `run_dir`；`_prune_backups()` 同步清理超过 `LOCK_STALE_SECONDS` 的残留未完成/损坏目录。
- 显式空 `path` 在 `_update_plan()` 阶段报 `update_plan_failed`；黑名单/越界 `path` 在 `_validate_plan_path()` / `_snapshot_plan()` 阶段报 `backup_failed`（均阻断在正式 `tfs update` 之前）。
- `_validate_plan_path()` 额外拒绝：含 `/`/`\` 或 `.`/`..` 的 `name`；位于 `BACKUP_ROOT`/`TRANFU_HOME`/`TFS_HOME` 内部的路径；`Path.home().parent` 以及系统根目录（`/etc`、`/usr`、`/bin`、`/sbin`、`/System`、`/Library`、`/private/etc` 及非 `folders`/`tmp` 的 `/var`）。
- `rollback()` 强制要求 `manifest["items"]` 为 `list` 且每条已复制项的 `backup` 严格匹配 `^items/\d{4}$` 且非符号链接。
