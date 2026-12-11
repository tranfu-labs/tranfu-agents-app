"""tf_hooks 契约测试：每个 runtime 的 hook 必须 source 各自的身份文件，
避免同机多 agent 共用 tf_env.sh 互相覆盖、把活动串到别的 agent 头上。"""
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "shims"))

import tf_hooks


def test_command_is_per_runtime():
    c = tf_hooks._command("claude")
    x = tf_hooks._command("codex")
    assert "tf_env.claude-code.sh" in c and "tf_hook.py" in c
    assert "tf_env.codex.sh" in x
    # 关键：不再 source 会被覆盖的全局 tf_env.sh
    assert "tf_env.sh" not in c.replace("tf_env.claude-code.sh", "")
    assert c != x


def test_install_writes_per_runtime_command():
    cfg = {}
    changed, _ = tf_hooks.install_hooks(cfg, "claude")
    assert changed
    cmd = cfg["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    assert "tf_env.claude-code.sh" in cmd


def test_install_upgrades_old_shared_command():
    # 模拟旧安装：hook 源了共享 tf_env.sh（会被别的 agent 覆盖）
    old = '. "$HOME/.tranfu/tf_env.sh" 2>/dev/null; python3 "$HOME/.tranfu/tf_hook.py"'
    cfg = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": old}]}]}}
    changed, actions = tf_hooks.install_hooks(cfg, "claude")
    assert changed and any("upgraded" in a for a in actions)
    cmd = cfg["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    assert "tf_env.claude-code.sh" in cmd          # 已升级到 per-runtime
    assert tf_hooks._is_tranfu_hook(cfg["hooks"]["SessionStart"][0]["hooks"][0])


def test_idempotent_no_change_on_reinstall():
    cfg = {}
    tf_hooks.install_hooks(cfg, "claude")
    changed, actions = tf_hooks.install_hooks(cfg, "claude")   # 再装一次
    assert changed is False and actions == ["already installed"]


def test_codex_cli_install_and_uninstall_manage_guard(tmp_path, monkeypatch):
    settings = tmp_path / "hooks.json"
    calls = []
    monkeypatch.setattr(tf_hooks, "_manage_codex_guard",
                        lambda action, path: calls.append((action, Path(path))) or True)

    assert tf_hooks.main(["--target", "codex", "--settings", str(settings), "install"]) == 0
    assert tf_hooks.main(["--target", "codex", "--settings", str(settings), "uninstall"]) == 0
    assert calls == [("install", settings), ("uninstall", settings)]


def test_claude_cli_does_not_manage_codex_guard(tmp_path, monkeypatch):
    settings = tmp_path / "settings.json"
    monkeypatch.setattr(
        tf_hooks, "_manage_codex_guard",
        lambda *_args: (_ for _ in ()).throw(AssertionError("must not run")),
    )
    assert tf_hooks.main(["--target", "claude", "--settings", str(settings), "install"]) == 0


def test_antigravity_install_preserves_other_named_hooks_and_is_idempotent():
    cfg = {
        "user-linter": {
            "PostToolUse": [
                {"matcher": "edit_file", "hooks": [{"type": "command", "command": "./lint.sh"}]}
            ]
        }
    }
    changed, actions = tf_hooks.install_hooks(cfg, "antigravity")
    assert changed is True
    assert "user-linter" in cfg
    entry = cfg[tf_hooks.ANTIGRAVITY_HOOK_KEY]
    assert entry["enabled"] is True
    assert set(entry.keys()) == {"enabled", "SessionStart", "PreInvocation", "PostToolUse", "Stop"}
    # Flat lists for SessionStart / PreInvocation / Stop; grouped matcher for PostToolUse
    assert "tf_env.antigravity.sh" in entry["SessionStart"][0]["command"]
    assert "tf_env.antigravity.sh" in entry["PreInvocation"][0]["command"]
    assert "tf_env.antigravity.sh" in entry["Stop"][0]["command"]
    assert entry["PostToolUse"][0]["matcher"] == "*"
    assert "tf_env.antigravity.sh" in entry["PostToolUse"][0]["hooks"][0]["command"]
    assert tf_hooks.hook_counts(cfg, "antigravity") == {
        "SessionStart": 1, "PreInvocation": 1, "PostToolUse": 1, "Stop": 1,
    }

    changed2, actions2 = tf_hooks.install_hooks(cfg, "antigravity")
    assert changed2 is False and actions2 == ["already installed"]


def test_antigravity_cli_install_status_uninstall_restore(tmp_path):
    settings = tmp_path / "hooks.json"
    settings.write_text('{"custom-hook": {"Stop": [{"type": "command", "command": "echo hi"}]}}\n',
                        encoding="utf-8")

    assert tf_hooks.main(["--target", "antigravity", "--settings", str(settings), "install"]) == 0
    assert tf_hooks.main(["--target", "antigravity", "--settings", str(settings), "status", "--json"]) == 0
    cfg, _ = tf_hooks._load_settings(settings)
    assert "custom-hook" in cfg
    assert tf_hooks.ANTIGRAVITY_HOOK_KEY in cfg

    assert tf_hooks.main(["--target", "antigravity", "--settings", str(settings), "uninstall"]) == 0
    cfg_after, _ = tf_hooks._load_settings(settings)
    assert "custom-hook" in cfg_after
    assert tf_hooks.ANTIGRAVITY_HOOK_KEY not in cfg_after

    assert tf_hooks.main(["--target", "antigravity", "--settings", str(settings), "restore"]) == 0
    cfg_restored, _ = tf_hooks._load_settings(settings)
    assert tf_hooks.ANTIGRAVITY_HOOK_KEY in cfg_restored


def test_antigravity_ensure_skips_when_not_installed(tmp_path):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    tranfu_home = tmp_path / "tranfu"
    tranfu_home.mkdir()
    (tranfu_home / "tf_env.sh").write_text('export TF_SERVER="https://b.test"\n', encoding="utf-8")

    detected, changed, actions = tf_hooks.ensure_antigravity(home=fake_home, tranfu_home=tranfu_home)
    assert (detected, changed, actions) == (False, False, ["not detected"])
    assert not (tranfu_home / "tf_env.antigravity.sh").exists()
    assert not (fake_home / ".gemini" / "config" / "hooks.json").exists()


def test_antigravity_ensure_generates_isolated_env_and_installs_hooks(tmp_path):
    fake_home = tmp_path / "home"
    (fake_home / ".gemini" / "antigravity").mkdir(parents=True)
    tranfu_home = tmp_path / "tranfu"
    tranfu_home.mkdir()
    (tranfu_home / "tf_env.sh").write_text(
        'export TF_SERVER="https://b.test"\n'
        'export TF_KEY="secret"\n'
        'export TF_OPERATOR="Wing"\n'
        'export TF_AUTO_UPDATE="1"\n'
        'export TF_RUNTIME="codex"\n'
        'export TF_AGENT="M5 Macbook Pro Codex"\n'
        'export TF_ROLE="写代码"\n'
        'export TF_MODELS="gpt-5"\n',
        encoding="utf-8",
    )

    detected, changed, _actions = tf_hooks.ensure_antigravity(home=fake_home, tranfu_home=tranfu_home)
    assert (detected, changed) == (True, True)

    env_text = (tranfu_home / "tf_env.antigravity.sh").read_text(encoding="utf-8")
    assert 'export TF_SERVER="https://b.test"' in env_text
    assert 'export TF_KEY="secret"' in env_text
    assert 'export TF_OPERATOR="Wing"' in env_text
    assert 'export TF_RUNTIME="antigravity"' in env_text
    assert 'export TF_AGENT="Antigravity"' in env_text
    assert "unset TF_ROLE TF_ABOUT TF_TIPS TF_MODELS" in env_text
    assert "M5 Macbook Pro Codex" not in env_text
    assert "写代码" not in env_text

    hooks_file = fake_home / ".gemini" / "config" / "hooks.json"
    assert hooks_file.exists()
    cfg, _ = tf_hooks._load_settings(hooks_file)
    assert tf_hooks.ANTIGRAVITY_HOOK_KEY in cfg

    # Second ensure is a no-op
    detected2, changed2, actions2 = tf_hooks.ensure_antigravity(home=fake_home, tranfu_home=tranfu_home)
    assert (detected2, changed2, actions2) == (True, False, ["already installed"])


def test_antigravity_ensure_respects_opt_out(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    (fake_home / ".gemini" / "antigravity").mkdir(parents=True)
    monkeypatch.setenv("TF_ANTIGRAVITY_HOOKS", "0")
    detected, changed, actions = tf_hooks.ensure_antigravity(home=fake_home, tranfu_home=tmp_path)
    assert (detected, changed, actions) == (False, False, ["disabled"])
