# 任务清单：fix-skill-update-plan-compat-and-retry

- [x] T1. 在 `tranfu-skills-cli` 补齐多 runtime 同名 skill 与 `hermes` 默认/命名 profile 的 `update --check-only --json` / `--skills-only --json` `path` 契约测试并通过 `lint/test/build`。
- [x] T2. 更新 `shims/tf_skill_update.py`：实现 `tfs <= 0.7.0` 本地 `installed.json` 严格唯一匹配回退、当日成功去重与失败重试、`last_error`/`last_failed_at` 保留与 `status --json` 暴露、空计划不淘汰真实备份、路径与 rollback 安全加固。
- [x] T3. 扩充 `tests/test_skill_update.py` 覆盖全部新行为与边界条件，跑通 pytest 与零 mock 端到端验证。
- [x] T4. 同步 `openspec/specs/onboarding/spec.md`、`AGENTS.md`、`docs/architecture/module-map.md`、`UPDATE.md`。
- [x] T5. 补齐 S3 异常诊断与清理：`last_error_detail` / `failed_skills` 暴露于 `status --json`、`rollback_failed` 刷新 `last_error`、未完成备份目录即时/定期清理及对应单测与零 mock E2E 验证。
