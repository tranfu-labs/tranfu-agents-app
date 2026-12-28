# Tasks: antigravity-skill-tracking

- [x] `shims/tf_hook.py`：实现 Antigravity `PostToolUse`（`read_file` / `view_file` / `run_command`）的 Skill 路径匹配、builtin 排除、frontmatter `name:` 归一化及多 Skill 补充上报。
- [x] `shims/tf_profile.py`：为 `antigravity` / `agy` 补充插件 skills 与工作区别名目录扫描。
- [x] `frontend/src/lib/utils.ts`：为 `RT` 补充 `antigravity` / `agy` 展示名称。
- [x] `tests/test_hook.py` & `tests/test_profile.py`：补充完整单元测试并跑通全量测试。
- [x] 同步 `openspec/specs/ingest/spec.md`、`docs/architecture/module-map.md` 中的规则描述。
- [x] 启动本地测试 collector 进行端到端实测，验证 `read_file` / `run_command` / builtin 排除 / `/api/skills` 统计闭环。
