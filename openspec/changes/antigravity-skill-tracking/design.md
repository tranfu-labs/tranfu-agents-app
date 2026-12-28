# Design: antigravity-skill-tracking

## 1. Antigravity `PostToolUse` Skill 实时提取 (`shims/tf_hook.py`)

Antigravity 的 `"tranfu-telemetry"` 命名钩子已挂载 `PostToolUse (matcher: "*")`，每次工具调用完成后 stdin 携带 camelCase protojson：

```json
{
  "hookEventName": "PostToolUse",
  "conversationId": "...",
  "cwd": "/path/to/workspace",
  "toolCall": {
    "name": "read_file",
    "args": { "Path": "/Users/alice/.agents/skills/agent-iter-craft/SKILL.md" }
  },
  "error": ""
}
```

### 触发守门
仅当全部条件满足时提取 Skill：
1. `TF_REPORT_SKILLS != "0"`；
2. `_is_antigravity_payload(d)` 为真且 `ev == "PostToolUse"`；
3. `not d.get("error")`（工具失败不计入）；
4. `tool.casefold()` 属于 `{"read_file", "view_file", "run_command"}`（天然排除 `edit_file` / `write_file` 等编辑操作）。

### 路径白名单与排除规则
从 `read_file`/`view_file` 的 `Path` / `AbsolutePath` / `path` / `file_path` / `target_file`，或 `run_command` 的 `CommandLine` / `command` / `cmd` 中匹配以下合法已安装 Skill 路径（支持绝对路径、`~`、`$HOME` 以及相对工作区路径，允许 1 层可选分类目录）：

- `~/.gemini/config/skills/(?:<cat>/)?<name>/SKILL.md`
- `~/.gemini/config/plugins/<plugin>/skills/(?:<cat>/)?<name>/SKILL.md`
- `~/.gemini/antigravity/plugins/<plugin>/skills/(?:<cat>/)?<name>/SKILL.md`
- `<any_prefix>/(?:\.agents|\.agent|_agents|_agent)/skills/(?:<cat>/)?<name>/SKILL.md`（覆盖 `~/.agents/skills`、工作区与 worktree）

**明确排除**：
- Antigravity 内置 Skill：`.../antigravity/builtin/skills/...`（不统计）
- 归档目录：路径含 `/.archive/`
- 仓库根目录或非标准目录的散落 `SKILL.md`
- 含通配符或 shell 元字符的非法目录名

### Slug 归一化与上报策略
- 若命中的 `SKILL.md` 在本机可读（支持按 `~` / `$HOME` / `cwd` 展开），best-effort 读取前 2048 字节解析 YAML frontmatter `name:` 字段（与 `tf_profile._parse_skill_md` 同口径），否则回退为 `SKILL.md` 的直接父目录名，截断至 `160` 字符。
- 单条工具调用命中 1 个 Skill（99% 场景）：直接作为 `--skill <slug>` 附加在 `resolve(d)` 返回的 `tf_report.py` 参数中，**零额外子进程与 HTTP 请求**；保留 `--step "tool done: <tool>"` 不破坏步骤展示。
- 单条 `run_command` 命中多个不同 Skill：首个随主 `PostToolUse` 上报，其余去重后在 `main()` 中依次补充上报（服务端 `(session_id, skill, mode)` 幂等去重）。
- **隐私边界**：仅向服务端上报归一化后的 Skill slug，绝不上报路径、命令或文件内容。

## 2. 装机态扫描对齐 (`shims/tf_profile.py`)

`_skill_sources("antigravity", cwd)` 在原有 `~/.gemini/config/skills`、`~/.agents/skills`、`<cwd>/.agents/skills` 基础上，补充：
- `~/.gemini/config/plugins/*/skills`
- `<cwd>/.agent/skills`、`<cwd>/_agents/skills`、`<cwd>/_agent/skills`

保持不扫描 `~/.gemini/antigravity/builtin/skills`，与使用态排除内置 Skill 口径一致。

## 3. 前端运行时标签 (`frontend/src/lib/utils.ts`)

在 `RT` 映射表补充 `'antigravity': 'Antigravity'` 与 `'agy': 'Antigravity'`，保证 SKILLS 页、Agents 页及详情页展示规范名称。
