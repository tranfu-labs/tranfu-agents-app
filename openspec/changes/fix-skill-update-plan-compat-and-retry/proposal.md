# 提案：fix-skill-update-plan-compat-and-retry

- 状态：Implemented

## 背景
1. `tfs 0.8.0` 已在 `tfs update --skills-only --check-only --json` 输出绝对 `path`，但部分协作者机器仍安装 `tfs 0.5.0–0.7.0`（或 `skill-update-config.json` 缓存指向旧 NVM 入口），其 `outdated` 计划项缺少 `path`，导致 `tf_skill_update.py` 直接以 `update_plan_failed` 停止。
2. 现有 `run_update()` 在任何失败（如开机未连 VPN、`update_plan_failed`、`completed_with_errors`）后都写入 `last_attempt_local_day`，使当天后续 `StartCalendarInterval` 定时任务被 `already_attempted_today` 跳过；且跳过/`busy`/`disabled` 会覆写 `skill-update-state.json` 的 `status` 并抹掉 `error`，掩盖故障诊断。
3. 连续多天无更新（`items == []`）时仍创建空 backup run 并执行 `_prune_backups(keep=3)`，会把真正有更新内容的旧备份淘汰掉。

## 提案
1. `shims/tf_skill_update.py` 优先使用 `outdated.path`；仅当 `path` 键缺失时，只读解析本地 `~/.tfs/installed.json`（绝不调用 `tfs installed --json`，绝不 `stat` 无关 `project`/Documents 目录），按规范化 `(name, runtime, scope)` 严格唯一匹配（`len(matches) == 1`），歧义/缺失/损坏一律 fail-closed 返回 `update_plan_failed`。
2. 改为仅在当日干净成功（`updated` 或无失败 `noop`）后记录 `last_success_local_day` 并做当日去重；失败或 `completed_with_errors` 允许当天后续调度重试，持久化 `last_error` 与 `last_failed_at` 并在 `status --json` 暴露；`already_attempted_today`/`busy`/`disabled` 不覆写持久化状态；干净成功后清除 `last_error`/`last_failed_at`。
3. 计划为空（`items == []`）时不创建空备份目录、不触发 `_prune_backups()`，保留既有真实备份 run，仍原样调用 `tfs update --skills-only --json`。
4. 加固 `_validate_plan_path()` 与 `rollback()`，拒绝内部目录（`~/.tranfu`、`~/.tfs`）、系统根目录与非 `items/\d{4}` 的备份条目路径。

## 影响
- `shims/tf_skill_update.py`
- `tests/test_skill_update.py`
- `openspec/specs/onboarding/spec.md`、`AGENTS.md`、`docs/architecture/module-map.md`、`UPDATE.md`
- 配套仓库 `tranfu-skills-cli`：`tests/update.test.ts` 补齐多 runtime 同名 skill 与 `hermes` 默认/命名 profile 的 `path` 契约测试。
