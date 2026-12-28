"""tf_profile 技能探测契约测试：按 runtime 区分软链处理。
Hermes 把核心技能(lark-*)软链进自己的 skills 目录 —— 必须算它的；
Claude 的 skills 目录里从共享池软链进来的 —— 是借来的，不算。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "shims"))

import tf_profile


def _mk_skill(d, name, display_name="", display_name_zh=""):
    d.mkdir(parents=True, exist_ok=True)
    labels = ""
    if display_name:
        labels += f"display_name: {display_name}\n"
    if display_name_zh:
        labels += f"display_name_zh: {display_name_zh}\n"
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\n{labels}description: x\n---\n", encoding="utf-8")


def test_detect_skills_reports_bilingual_display_names(tmp_path, monkeypatch):
    monkeypatch.setattr(tf_profile, "HOME", tmp_path)
    _mk_skill(
        tmp_path / ".codex" / "skills" / "openspec-driven-development",
        "openspec-driven-development",
        "OpenSpec-Driven Development",
        "OpenSpec 驱动开发",
    )
    item = tf_profile.detect_skills(str(tmp_path), "codex")["local"][0]
    assert item["name"] == "openspec-driven-development"
    assert item["display_name"] == "OpenSpec-Driven Development"
    assert item["display_name_zh"] == "OpenSpec 驱动开发"


def test_hermes_counts_symlinked_core_skills(tmp_path, monkeypatch):
    monkeypatch.setattr(tf_profile, "HOME", tmp_path)
    # 共享池里的真实 lark 技能
    pool = tmp_path / ".agents" / "skills"
    _mk_skill(pool / "lark-base", "lark-base")
    hs = tmp_path / ".hermes" / "skills"
    hs.mkdir(parents=True)
    (hs / "lark-base").symlink_to(pool / "lark-base")     # 多儿软链进来的核心技能
    _mk_skill(hs / "dogfood", "dogfood")                  # 顶层真目录
    _mk_skill(hs / "feishu" / "card", "feishu-card")      # category/skill 两层

    names = {s["name"] for s in tf_profile.detect_skills(str(tmp_path), "hermes")["local"]}
    assert {"lark-base", "dogfood", "feishu-card"} <= names   # 软链也算 hermes 的


def test_claude_skips_borrowed_symlinks(tmp_path, monkeypatch):
    monkeypatch.setattr(tf_profile, "HOME", tmp_path)
    pool = tmp_path / ".agents" / "skills"
    _mk_skill(pool / "lark-base", "lark-base")
    cs = tmp_path / ".claude" / "skills"
    cs.mkdir(parents=True)
    (cs / "lark-base").symlink_to(pool / "lark-base")     # 借进 claude 目录
    _mk_skill(cs / "gstack", "gstack")                    # claude 自己装的真目录

    names = {s["name"] for s in tf_profile.detect_skills(str(tmp_path), "claude-code")["local"]}
    assert "gstack" in names and "lark-base" not in names  # 借来的软链不算


def test_codex_reads_own_model_not_claude(tmp_path, monkeypatch):
    """codex 卡的模型来自 ~/.codex/config.toml，不得借用同机 Claude 的 settings.json。"""
    monkeypatch.setattr(tf_profile, "HOME", tmp_path)
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "config.toml").write_text('model = "gpt-5-codex"\n', encoding="utf-8")
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text('{"model": "claude-opus-4-8"}', encoding="utf-8")
    cwd = tmp_path / "proj"; cwd.mkdir()
    cfg = tf_profile.detect_config(str(cwd), "codex")
    assert cfg and cfg.get("model") == "gpt-5-codex"   # 读自己的，不串 Claude 的


def test_codex_without_model_reports_none_not_borrowed(tmp_path, monkeypatch):
    """codex 没显式配 model（登录默认）时报 None —— 不谎报同机 Claude 的模型。"""
    monkeypatch.setattr(tf_profile, "HOME", tmp_path)
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "config.toml").write_text('approval_policy = "on-request"\n', encoding="utf-8")
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text('{"model": "claude-opus-4-8"}', encoding="utf-8")
    cwd = tmp_path / "proj"; cwd.mkdir()
    cfg = tf_profile.detect_config(str(cwd), "codex")
    assert cfg is None or "model" not in cfg   # 宁可不报，也不借 Claude 的


def test_openclaw_skills_from_own_dirs(tmp_path, monkeypatch):
    """OpenClaw 从自己的 skills 目录探测(workspace > ~/.agents > ~/.openclaw),不再只看 ~/.claude。"""
    monkeypatch.setattr(tf_profile, "HOME", tmp_path)
    _mk_skill(tmp_path / ".openclaw" / "skills" / "radar", "radar")              # managed/local
    _mk_skill(tmp_path / ".agents" / "skills" / "shared-tool", "shared-tool")    # machine-shared
    ws = tmp_path / "workspace"
    _mk_skill(ws / "skills" / "ws-skill", "ws-skill")                            # per-agent workspace
    names = {s["name"] for s in tf_profile.detect_skills(str(ws), "openclaw")["local"]}
    assert {"radar", "shared-tool", "ws-skill"} <= names


def test_openclaw_model_from_codex_home(tmp_path, monkeypatch):
    """OpenClaw 后端配置存在时,模型来自 per-agent codex-home 的 config.toml。"""
    monkeypatch.setattr(tf_profile, "HOME", tmp_path)
    ch = tmp_path / ".openclaw" / "agents" / "lobster1" / "agent" / "codex-home"
    ch.mkdir(parents=True)
    (ch / "config.toml").write_text('model = "claude-sonnet-4-6"\n', encoding="utf-8")
    cfg = tf_profile.detect_config(str(tmp_path / "ws"), "openclaw")
    assert cfg and cfg.get("model") == "claude-sonnet-4-6"


def test_openclaw_label_case_insensitive(monkeypatch):
    """注册成驼峰 OpenClaw 也能识别成 runtime(label/版本命令大小写不敏感)。"""
    assert tf_profile.RT_LABEL.get("openclaw") == "OpenClaw"
    monkeypatch.setattr(tf_profile, "_sh", lambda cmd: "")   # 模拟未安装 openclaw 命令
    assert tf_profile.detect_version("OpenClaw") == "OpenClaw"


def test_collect_includes_local_shim_version(tmp_path, monkeypatch):
    monkeypatch.setattr(tf_profile, "SHIM_DIR", tmp_path)
    (tmp_path / "manifest.json").write_text('{"version":"v-local"}', encoding="utf-8")
    # quick-cache is process-global; reset so the test doesn't see a prior value.
    tf_profile._QUICK_SHIM_CACHE["loaded"] = False
    tf_profile._QUICK_SHIM_CACHE["version"] = None
    p = tf_profile.collect(runtime="codex", cwd=str(tmp_path))
    assert p["shim_version"] == "v-local"


def test_quick_shim_version_caches_first_read(tmp_path, monkeypatch):
    """Hot path:多次调用只读盘一次。tf_report 现在每个事件都会调它,
    不能让短命的 hook 进程也付两次磁盘代价。"""
    monkeypatch.setattr(tf_profile, "SHIM_DIR", tmp_path)
    (tmp_path / "manifest.json").write_text('{"version":"v1"}', encoding="utf-8")
    tf_profile._QUICK_SHIM_CACHE["loaded"] = False
    tf_profile._QUICK_SHIM_CACHE["version"] = None

    reads = []
    orig_read = tf_profile._read_json
    monkeypatch.setattr(tf_profile, "_read_json", lambda p: (reads.append(p), orig_read(p))[1])

    assert tf_profile.quick_shim_version() == "v1"
    assert tf_profile.quick_shim_version() == "v1"
    assert tf_profile.quick_shim_version() == "v1"
    # 改文件:缓存仍命中(只读一次)
    (tmp_path / "manifest.json").write_text('{"version":"v2"}', encoding="utf-8")
    assert tf_profile.quick_shim_version() == "v1"
    assert len(reads) == 1


def test_quick_shim_version_returns_none_when_manifest_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(tf_profile, "SHIM_DIR", tmp_path)
    tf_profile._QUICK_SHIM_CACHE["loaded"] = False
    tf_profile._QUICK_SHIM_CACHE["version"] = None
    assert tf_profile.quick_shim_version() is None


def test_antigravity_skills_includes_plugins_and_workspace_aliases_excludes_builtin(tmp_path, monkeypatch):
    monkeypatch.setattr(tf_profile, "HOME", tmp_path)
    _mk_skill(tmp_path / ".gemini" / "config" / "skills" / "pr-gate", "pr-gate")
    _mk_skill(tmp_path / ".agents" / "skills" / "agent-iter-craft", "agent-iter-craft")
    _mk_skill(
        tmp_path / ".gemini" / "config" / "plugins" / "chrome-devtools-plugin" / "skills" / "chrome-devtools",
        "chrome-devtools",
    )
    _mk_skill(
        tmp_path / ".gemini" / "antigravity" / "plugins" / "extra-plugin" / "skills" / "extra-plugin-skill",
        "extra-plugin-skill",
    )
    _mk_skill(tmp_path / ".gemini" / "antigravity" / "builtin" / "skills" / "conversations", "conversations")

    ws = tmp_path / "workspace"
    _mk_skill(ws / ".agents" / "skills" / "ws-a", "ws-a")
    _mk_skill(ws / ".agent" / "skills" / "ws-b", "ws-b")
    _mk_skill(ws / "_agents" / "skills" / "ws-c", "ws-c")
    _mk_skill(ws / "_agent" / "skills" / "ws-d", "ws-d")

    names = {s["name"] for s in tf_profile.detect_skills(str(ws), "antigravity")["local"]}
    assert {
        "pr-gate", "agent-iter-craft", "chrome-devtools", "extra-plugin-skill",
        "ws-a", "ws-b", "ws-c", "ws-d",
    } <= names
    assert "conversations" not in names
