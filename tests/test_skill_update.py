"""Daily tfs update runner: backup, schedule, and rollback contracts."""
import json
import os
import plistlib
import shlex
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "shims"))

import tf_skill_update as updater


def _use_home(tmp_path, monkeypatch):
    root = tmp_path / ".tranfu"
    tfs_home = tmp_path / ".tfs"
    monkeypatch.setattr(updater, "TRANFU_HOME", root)
    monkeypatch.setattr(updater, "TFS_HOME", tfs_home)
    monkeypatch.setattr(updater, "CONFIG_PATH", root / "skill-update-config.json")
    monkeypatch.setattr(updater, "STATE_PATH", root / "skill-update-state.json")
    monkeypatch.setattr(updater, "LOCK_PATH", root / ".skill-update.lock")
    monkeypatch.setattr(updater, "BACKUP_ROOT", root / "skill-backups")
    monkeypatch.setattr(updater, "TFS_REGISTRY", tfs_home / "installed.json")
    monkeypatch.setattr(updater, "PLIST_PATH", tmp_path / "LaunchAgents" / f"{updater.LABEL}.plist")
    units = tmp_path / "systemd" / "user"
    monkeypatch.setattr(updater, "SYSTEMD_USER_DIR", units)
    monkeypatch.setattr(updater, "SYSTEMD_SERVICE", units / "tranfu-skill-update.service")
    monkeypatch.setattr(updater, "SYSTEMD_TIMER", units / "tranfu-skill-update.timer")
    updater._write_json_atomic(updater.CONFIG_PATH, {"schema": 1, "enabled": True,
                                                      "hour": 10, "minute": 20})
    return root, tfs_home


def test_run_backs_up_only_tfs_update_plan_before_exact_update(tmp_path, monkeypatch):
    _root, tfs_home = _use_home(tmp_path, monkeypatch)
    first = tmp_path / "skills" / "alpha"
    second = tmp_path / "project" / ".codex" / "skills" / "beta"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    (first / "SKILL.md").write_text("alpha-old", encoding="utf-8")
    (second / "SKILL.md").write_text("beta-old", encoding="utf-8")
    tfs_home.mkdir(parents=True)
    (tfs_home / "installed.json").write_text('{"version":1}', encoding="utf-8")
    plan = [
        {"name": "alpha", "path": str(first), "scope": "user",
         "runtime": "codex", "status": "outdated"},
        {"name": "beta", "path": str(second), "scope": "project",
         "runtime": "codex", "status": "noop"},
    ]
    calls = []

    def fake_exec(args, timeout=updater.COMMAND_TIMEOUT, env=None):
        calls.append(list(args))
        if args[1:] == ["update", "--skills-only", "--check-only", "--json"]:
            return {"returncode": 0, "stdout": json.dumps({"skills": plan}), "stderr": ""}
        if args[1:] == ["update", "--skills-only", "--json"]:
            assert any((p / "items" / "0001" / "SKILL.md").exists()
                       for p in updater.BACKUP_ROOT.iterdir())
            return {"returncode": 0, "stdout": json.dumps({
                "skills": [{"name": "alpha", "status": "updated"},
                           {"name": "beta", "status": "noop"}],
            }), "stderr": ""}
        raise AssertionError(args)

    monkeypatch.setattr(updater, "_resolve_tfs", lambda config=None: "/fake/tfs")
    monkeypatch.setattr(updater, "_exec", fake_exec)
    now = datetime(2026, 9, 3, 4, 0, tzinfo=timezone.utc)

    result = updater.run_update(now=now)

    assert calls == [
        ["/fake/tfs", "update", "--skills-only", "--check-only", "--json"],
        ["/fake/tfs", "update", "--skills-only", "--json"],
    ]
    assert result["status"] == "updated"
    manifest = next(updater.BACKUP_ROOT.iterdir()) / "manifest.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert data["complete"] is True
    assert [item["status"] for item in data["items"]] == ["copied"]
    assert data["items"][0]["path"] == str(first)
    assert not any(item.get("path") == str(second) for item in data["items"])
    assert (manifest.parent / "tfs-installed.json").read_text(encoding="utf-8") == '{"version":1}'


def test_unsafe_or_failed_backup_stops_before_update(tmp_path, monkeypatch):
    _use_home(tmp_path, monkeypatch)
    calls = []

    def fake_exec(args, timeout=updater.COMMAND_TIMEOUT, env=None):
        calls.append(list(args))
        return {"returncode": 0, "stdout": json.dumps({
            "skills": [{"name": Path.home().name, "path": str(Path.home()),
                        "status": "outdated"}],
        }), "stderr": ""}

    monkeypatch.setattr(updater, "_resolve_tfs", lambda config=None: "/fake/tfs")
    monkeypatch.setattr(updater, "_exec", fake_exec)

    result = updater.run_update(now=datetime(2026, 9, 4, tzinfo=timezone.utc))

    assert result["status"] == "failed"
    assert result["error"] == "backup_failed"
    assert calls == [["/fake/tfs", "update", "--skills-only", "--check-only", "--json"]]


def test_same_local_day_does_not_run_twice(tmp_path, monkeypatch):
    _use_home(tmp_path, monkeypatch)
    updater._write_json_atomic(updater.STATE_PATH, {
        "schema": 1, "last_attempt_local_day": "2026-09-03", "status": "noop",
    })
    monkeypatch.setattr(updater, "_resolve_tfs",
                        lambda config=None: (_ for _ in ()).throw(AssertionError("must not resolve")))
    now = datetime(2026, 9, 3, 12, 0).astimezone()

    assert updater.run_update(now=now)["reason"] == "already_attempted_today"


def test_minimal_launchagent_path_resolves_node_next_to_tfs(tmp_path, monkeypatch):
    _use_home(tmp_path, monkeypatch)
    bin_dir = tmp_path / "nvm" / "versions" / "node" / "v24" / "bin"
    bin_dir.mkdir(parents=True)
    node = bin_dir / "node"
    tfs = bin_dir / "tfs"
    node.write_text(
        "#!/bin/sh\nexec %s \"$@\"\n" % shlex.quote(sys.executable),
        encoding="utf-8",
    )
    tfs.write_text(
        "#!/usr/bin/env node\n"
        "import json, sys\n"
        "args = sys.argv[1:]\n"
        "if args == ['--version']:\n"
        "    print('9.9.9')\n"
        "elif args == ['update', '--skills-only', '--check-only', '--json']:\n"
        "    print(json.dumps({'skills': []}))\n"
        "elif args == ['update', '--skills-only', '--json']:\n"
        "    print(json.dumps({'skills': []}))\n"
        "else:\n"
        "    raise SystemExit(2)\n",
        encoding="utf-8",
    )
    node.chmod(0o755)
    tfs.chmod(0o755)
    config = updater._load_config()
    config["tfs_path"] = str(tfs)
    updater._save_config(config)
    monkeypatch.setenv("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    monkeypatch.delenv("TF_TFS_BIN", raising=False)

    result = updater.run_update(
        force=True, now=datetime(2026, 9, 5, 4, 0, tzinfo=timezone.utc),
    )

    assert result["status"] == "noop"
    assert not result.get("backup_run")
    assert not updater.BACKUP_ROOT.exists()
    assert updater._load_config()["tfs_path"] == str(tfs)


def test_outdated_plan_without_path_stops_before_update(tmp_path, monkeypatch):
    _use_home(tmp_path, monkeypatch)
    calls = []

    def fake_exec(args, timeout=updater.COMMAND_TIMEOUT, env=None):
        calls.append(list(args))
        return {"returncode": 0, "stdout": json.dumps({
            "skills": [{"name": "alpha", "status": "outdated"}],
        }), "stderr": ""}

    monkeypatch.setattr(updater, "_resolve_tfs", lambda config=None: "/fake/tfs")
    monkeypatch.setattr(updater, "_exec", fake_exec)

    result = updater.run_update(
        force=True, now=datetime(2026, 9, 6, 4, 0, tzinfo=timezone.utc),
    )

    assert result["status"] == "failed"
    assert result["error"] == "update_plan_failed"
    assert calls == [["/fake/tfs", "update", "--skills-only", "--check-only", "--json"]]


def test_explicit_rollback_restores_skill_and_registry(tmp_path, monkeypatch):
    _root, tfs_home = _use_home(tmp_path, monkeypatch)
    skill = tmp_path / "skills" / "alpha"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("old", encoding="utf-8")
    tfs_home.mkdir(parents=True)
    updater.TFS_REGISTRY.write_text("old-registry", encoding="utf-8")
    run_id, _run_dir = updater._snapshot_plan(
        [{"name": "alpha", "path": str(skill)}],
        datetime(2026, 9, 3, tzinfo=timezone.utc),
    )
    (skill / "SKILL.md").write_text("new", encoding="utf-8")
    updater.TFS_REGISTRY.write_text("new-registry", encoding="utf-8")

    result = updater.rollback(run_id)

    assert result["status"] == "rollback_completed"
    assert (skill / "SKILL.md").read_text(encoding="utf-8") == "old"
    assert updater.TFS_REGISTRY.read_text(encoding="utf-8") == "old-registry"


def test_launch_agent_install_is_idempotent_and_managed_only(tmp_path, monkeypatch):
    _use_home(tmp_path, monkeypatch)
    monkeypatch.setattr(updater.sys, "platform", "darwin")
    monkeypatch.setattr(updater, "_resolve_tfs", lambda config=None: "/fake/tfs")
    calls = []

    def fake_launchctl(args):
        calls.append(list(args))
        return args[0] != "print"

    monkeypatch.setattr(updater, "_launchctl", fake_launchctl)
    first = updater.install_schedule()
    second = updater.install_schedule()
    payload = plistlib.loads(updater.PLIST_PATH.read_bytes())

    assert first["status"] == second["status"] == "installed"
    assert first["changed"] is True and second["changed"] is False
    assert payload["Label"] == updater.LABEL
    assert payload["RunAtLoad"] is True
    assert payload["ProgramArguments"][-2:] == ["run", "--json"]
    assert all(Path(value).is_absolute() for value in payload["ProgramArguments"][:2])
    assert sum(call[0] == "bootstrap" for call in calls) == 2

    removed = updater.uninstall_schedule()
    assert removed["status"] == "uninstalled"
    assert not updater.PLIST_PATH.exists()


def test_ensure_schedule_preserves_disabled_preference(tmp_path, monkeypatch):
    _use_home(tmp_path, monkeypatch)
    updater._write_json_atomic(updater.CONFIG_PATH, {
        "schema": 1, "enabled": False, "hour": 10, "minute": 20,
    })
    monkeypatch.setattr(updater.sys, "platform", "darwin")
    monkeypatch.setattr(updater, "_launchctl", lambda _args: True)

    result = updater.ensure_schedule()

    assert result["status"] == "uninstalled"
    assert updater._load_config()["enabled"] is False
    assert not updater.PLIST_PATH.exists()


def test_linux_systemd_units_use_user_timer(tmp_path, monkeypatch):
    _use_home(tmp_path, monkeypatch)
    monkeypatch.setattr(updater.sys, "platform", "linux")
    monkeypatch.setattr(updater, "_resolve_tfs", lambda config=None: "/fake/tfs")
    monkeypatch.setattr(updater.shutil, "which", lambda name: "/bin/systemctl" if name == "systemctl" else None)
    calls = []
    monkeypatch.setattr(updater, "_exec", lambda args, timeout=updater.COMMAND_TIMEOUT, env=None:
                        calls.append(list(args)) or {"returncode": 0, "stdout": "", "stderr": ""})

    result = updater.install_schedule()

    assert result["status"] == "installed"
    timer = updater.SYSTEMD_TIMER.read_text(encoding="utf-8")
    service = updater.SYSTEMD_SERVICE.read_text(encoding="utf-8")
    assert "Persistent=true" in timer and "RandomizedDelaySec=30m" in timer
    assert "run --json" in service
    assert any(call[1:4] == ["--user", "enable", "--now"] for call in calls)


def test_prune_keeps_three_complete_runs(tmp_path, monkeypatch):
    _use_home(tmp_path, monkeypatch)
    for day in range(1, 5):
        skill = tmp_path / f"skills-{day}" / f"skill-{day}"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(str(day), encoding="utf-8")
        updater._snapshot_plan(
            [{"name": f"skill-{day}", "path": str(skill)}],
            datetime(2026, 9, day, tzinfo=timezone.utc),
        )
    updater._prune_backups()

    assert len(updater._complete_runs()) == 3


def test_legacy_plan_without_path_resolves_from_local_registry_multi_runtime_and_profile(
    tmp_path, monkeypatch
):
    _root, tfs_home = _use_home(tmp_path, monkeypatch)
    claude_dir = tmp_path / ".claude" / "skills" / "alpha"
    codex_dir = tmp_path / ".agents" / "skills" / "alpha"
    hermes_work_dir = tmp_path / ".hermes" / "profiles" / "work" / "skills" / "tranfu" / "alpha"
    docs_project_dir = tmp_path / "Documents" / "secret-repo" / ".claude" / "skills" / "alpha"
    for d, content in (
        (claude_dir, "claude-old"),
        (codex_dir, "codex-old"),
        (hermes_work_dir, "hermes-work-old"),
    ):
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(content, encoding="utf-8")
    tfs_home.mkdir(parents=True)
    registry = {
        "version": 1,
        "entries": [
            {"name": "alpha", "runtime": "claude-code", "scope": {"kind": "user"}, "path": str(claude_dir)},
            {"name": "alpha", "runtime": "codex", "scope": "user", "path": str(codex_dir)},
            {"name": "alpha", "runtime": "hermes", "scope": {"kind": "profile", "name": "work"}, "path": str(hermes_work_dir)},
            {"name": "alpha", "runtime": "claude-code", "scope": {"kind": "project"}, "path": str(docs_project_dir)},
        ],
    }
    updater.TFS_REGISTRY.write_text(json.dumps(registry), encoding="utf-8")

    calls = []

    def fake_exec(args, timeout=updater.COMMAND_TIMEOUT, env=None):
        calls.append(list(args))
        if args[1:] == ["update", "--skills-only", "--check-only", "--json"]:
            return {
                "returncode": 0,
                "stdout": json.dumps({
                    "skills": [
                        {"name": "alpha", "runtime": "claude-code", "scope": {"kind": "user"}, "status": "outdated"},
                        {"name": "alpha", "runtime": "codex", "scope": "user", "status": "outdated"},
                        {"name": "alpha", "runtime": "hermes", "scope": "profile:work", "status": "outdated"},
                    ]
                }),
                "stderr": "",
            }
        if args[1:] == ["update", "--skills-only", "--json"]:
            (claude_dir / "SKILL.md").write_text("claude-new", encoding="utf-8")
            (codex_dir / "SKILL.md").write_text("codex-new", encoding="utf-8")
            (hermes_work_dir / "SKILL.md").write_text("hermes-work-new", encoding="utf-8")
            return {
                "returncode": 0,
                "stdout": json.dumps({
                    "skills": [
                        {"name": "alpha", "runtime": "claude-code", "status": "updated"},
                        {"name": "alpha", "runtime": "codex", "status": "updated"},
                        {"name": "alpha", "runtime": "hermes", "status": "updated"},
                    ]
                }),
                "stderr": "",
            }
        raise AssertionError(args)

    monkeypatch.setattr(updater, "_resolve_tfs", lambda config=None: "/fake/tfs")
    monkeypatch.setattr(updater, "_exec", fake_exec)

    result = updater.run_update(now=datetime(2026, 9, 7, 4, 0, tzinfo=timezone.utc))

    assert result["status"] == "updated"
    assert calls == [
        ["/fake/tfs", "update", "--skills-only", "--check-only", "--json"],
        ["/fake/tfs", "update", "--skills-only", "--json"],
    ]
    manifest = json.loads(
        (updater.BACKUP_ROOT / result["backup_run"] / "manifest.json").read_text(encoding="utf-8")
    )
    backed_paths = {item["path"] for item in manifest["items"] if item["status"] == "copied"}
    assert backed_paths == {str(claude_dir), str(codex_dir), str(hermes_work_dir)}
    assert str(docs_project_dir) not in backed_paths

    rb = updater.rollback(result["backup_run"])
    assert rb["status"] == "rollback_completed"
    assert (claude_dir / "SKILL.md").read_text(encoding="utf-8") == "claude-old"
    assert (codex_dir / "SKILL.md").read_text(encoding="utf-8") == "codex-old"
    assert (hermes_work_dir / "SKILL.md").read_text(encoding="utf-8") == "hermes-work-old"


def test_legacy_tfs_050_omitted_scope_matches_user_and_ignores_project(tmp_path, monkeypatch):
    _root, tfs_home = _use_home(tmp_path, monkeypatch)
    user_dir = tmp_path / ".claude" / "skills" / "alpha"
    user_dir.mkdir(parents=True)
    (user_dir / "SKILL.md").write_text("v1", encoding="utf-8")
    tfs_home.mkdir(parents=True)
    updater.TFS_REGISTRY.write_text(
        json.dumps({
            "version": 1,
            "entries": [
                {"name": "alpha", "runtime": "claude-code", "scope": "user", "path": str(user_dir)},
                {"name": "alpha", "runtime": "claude-code", "scope": "project",
                 "path": str(tmp_path / "Documents" / "proj" / ".claude" / "skills" / "alpha")},
            ],
        }),
        encoding="utf-8",
    )

    def fake_exec(args, timeout=updater.COMMAND_TIMEOUT, env=None):
        if args[1:] == ["update", "--skills-only", "--check-only", "--json"]:
            return {
                "returncode": 0,
                "stdout": json.dumps({
                    "skills": [{"name": "alpha", "runtime": "claude-code", "status": "outdated"}]
                }),
                "stderr": "",
            }
        return {
            "returncode": 0,
            "stdout": json.dumps({"skills": [{"name": "alpha", "status": "updated"}]}),
            "stderr": "",
        }

    monkeypatch.setattr(updater, "_resolve_tfs", lambda config=None: "/fake/tfs")
    monkeypatch.setattr(updater, "_exec", fake_exec)

    result = updater.run_update(now=datetime(2026, 9, 8, 4, 0, tzinfo=timezone.utc))
    assert result["status"] == "updated"
    assert result["backup_run"]


def test_legacy_tfs_050_omitted_scope_fails_closed_when_profile_exists(tmp_path, monkeypatch):
    _root, tfs_home = _use_home(tmp_path, monkeypatch)
    tfs_home.mkdir(parents=True)
    updater.TFS_REGISTRY.write_text(
        json.dumps({
            "version": 1,
            "entries": [
                {"name": "alpha", "runtime": "hermes", "scope": "user",
                 "path": str(tmp_path / ".hermes" / "skills" / "tranfu" / "alpha")},
                {"name": "alpha", "runtime": "hermes", "scope": {"kind": "profile", "name": "work"},
                 "path": str(tmp_path / ".hermes" / "profiles" / "work" / "skills" / "tranfu" / "alpha")},
            ],
        }),
        encoding="utf-8",
    )
    calls = []

    def fake_exec(args, timeout=updater.COMMAND_TIMEOUT, env=None):
        calls.append(list(args))
        return {
            "returncode": 0,
            "stdout": json.dumps({
                "skills": [{"name": "alpha", "runtime": "hermes", "status": "outdated"}]
            }),
            "stderr": "",
        }

    monkeypatch.setattr(updater, "_resolve_tfs", lambda config=None: "/fake/tfs")
    monkeypatch.setattr(updater, "_exec", fake_exec)

    result = updater.run_update(now=datetime(2026, 9, 9, 4, 0, tzinfo=timezone.utc))
    assert result["status"] == "failed"
    assert result["error"] == "update_plan_failed"
    assert len(calls) == 1


def test_legacy_plan_fails_closed_on_ambiguous_corrupt_or_explicit_empty_path(tmp_path, monkeypatch):
    _root, tfs_home = _use_home(tmp_path, monkeypatch)
    tfs_home.mkdir(parents=True)
    skill_dir = tmp_path / ".claude" / "skills" / "alpha"
    skill_dir.mkdir(parents=True)
    monkeypatch.setattr(updater, "_resolve_tfs", lambda config=None: "/fake/tfs")

    # 1. Corrupt installed.json
    updater.TFS_REGISTRY.write_text("{bad-json", encoding="utf-8")
    monkeypatch.setattr(
        updater, "_exec",
        lambda args, timeout=updater.COMMAND_TIMEOUT, env=None: {
            "returncode": 0,
            "stdout": json.dumps({"skills": [{"name": "alpha", "runtime": "claude-code", "scope": "user", "status": "outdated"}]}),
            "stderr": "",
        },
    )
    res = updater.run_update(force=True, now=datetime(2026, 9, 10, 4, 0, tzinfo=timezone.utc))
    assert res["status"] == "failed" and res["error"] == "update_plan_failed"

    # 2. Ambiguous (>=2 matches)
    updater.TFS_REGISTRY.write_text(
        json.dumps({
            "version": 1,
            "entries": [
                {"name": "alpha", "runtime": "claude-code", "scope": "user", "path": str(skill_dir)},
                {"name": "alpha", "runtime": "claude-code", "scope": {"kind": "user"}, "path": str(skill_dir)},
            ],
        }),
        encoding="utf-8",
    )
    res = updater.run_update(force=True, now=datetime(2026, 9, 10, 5, 0, tzinfo=timezone.utc))
    assert res["status"] == "failed" and res["error"] == "update_plan_failed"

    # 3. Explicit empty path must NOT fall back to registry
    updater.TFS_REGISTRY.write_text(
        json.dumps({
            "version": 1,
            "entries": [
                {"name": "alpha", "runtime": "claude-code", "scope": "user", "path": str(skill_dir)},
            ],
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        updater, "_exec",
        lambda args, timeout=updater.COMMAND_TIMEOUT, env=None: {
            "returncode": 0,
            "stdout": json.dumps({"skills": [{"name": "alpha", "runtime": "claude-code", "scope": "user", "path": "", "status": "outdated"}]}),
            "stderr": "",
        },
    )
    res = updater.run_update(force=True, now=datetime(2026, 9, 10, 6, 0, tzinfo=timezone.utc))
    assert res["status"] == "failed" and res["error"] == "update_plan_failed"


def test_failed_run_allows_same_day_retry_and_preserves_then_clears_error(tmp_path, monkeypatch):
    _use_home(tmp_path, monkeypatch)
    morning = datetime(2026, 9, 11, 1, 0, tzinfo=timezone.utc)
    afternoon = datetime(2026, 9, 11, 5, 0, tzinfo=timezone.utc)
    evening = datetime(2026, 9, 11, 9, 0, tzinfo=timezone.utc)

    # Morning: offline / plan fails
    monkeypatch.setattr(updater, "_resolve_tfs", lambda config=None: "/fake/tfs")
    monkeypatch.setattr(
        updater, "_exec",
        lambda args, timeout=updater.COMMAND_TIMEOUT, env=None: {
            "returncode": 2, "stdout": "", "stderr": "network_error",
        },
    )
    r1 = updater.run_update(now=morning)
    assert r1["status"] == "failed"
    assert r1["last_error"] == "update_plan_failed"
    assert r1["last_failed_at"] == morning.isoformat()
    assert "last_success_local_day" not in r1

    st1 = updater.schedule_status()
    assert st1["last_result"] == "failed"
    assert st1["last_error"] == "update_plan_failed"
    assert st1["last_failed_at"] == morning.isoformat()

    # Afternoon (same local day, force=False): retries and succeeds
    calls = []

    def ok_exec(args, timeout=updater.COMMAND_TIMEOUT, env=None):
        calls.append(list(args))
        return {"returncode": 0, "stdout": json.dumps({"skills": []}), "stderr": ""}

    monkeypatch.setattr(updater, "_exec", ok_exec)
    r2 = updater.run_update(now=afternoon)
    assert r2["status"] == "noop"
    assert len(calls) == 2
    assert r2["last_success_local_day"] == afternoon.astimezone().date().isoformat()
    assert "last_error" not in r2
    assert "last_failed_at" not in r2

    st2 = updater.schedule_status()
    assert st2["last_result"] == "noop"
    assert st2["last_error"] == ""
    assert st2["last_failed_at"] == ""

    # Evening (same local day, force=False): deduplicated
    monkeypatch.setattr(
        updater, "_resolve_tfs",
        lambda config=None: (_ for _ in ()).throw(AssertionError("must not resolve")),
    )
    r3 = updater.run_update(now=evening)
    assert r3["status"] == "noop"
    assert r3["reason"] == "already_attempted_today"


def test_completed_with_errors_allows_same_day_retry_and_records_last_error(tmp_path, monkeypatch):
    _use_home(tmp_path, monkeypatch)
    morning = datetime(2026, 9, 12, 1, 0, tzinfo=timezone.utc)
    afternoon = datetime(2026, 9, 12, 5, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(updater, "_resolve_tfs", lambda config=None: "/fake/tfs")

    def partial_exec(args, timeout=updater.COMMAND_TIMEOUT, env=None):
        if "--check-only" in args:
            return {"returncode": 0, "stdout": json.dumps({"skills": []}), "stderr": ""}
        return {
            "returncode": 0,
            "stdout": json.dumps({"skills": [{"name": "alpha", "status": "failed"}]}),
            "stderr": "",
        }

    monkeypatch.setattr(updater, "_exec", partial_exec)
    r1 = updater.run_update(now=morning)
    assert r1["status"] == "completed_with_errors"
    assert r1["last_error"] == "partial_update_failed"
    assert r1["last_failed_at"] == morning.isoformat()
    assert "last_success_local_day" not in r1
    assert "last_success_at" not in r1

    # Retries on same day
    calls = []
    monkeypatch.setattr(
        updater, "_exec",
        lambda args, timeout=updater.COMMAND_TIMEOUT, env=None: (
            calls.append(list(args)) or {"returncode": 0, "stdout": json.dumps({"skills": []}), "stderr": ""}
        ),
    )
    r2 = updater.run_update(now=afternoon)
    assert r2["status"] == "noop"
    assert len(calls) == 2


def test_busy_and_disabled_do_not_clobber_persisted_error(tmp_path, monkeypatch):
    _use_home(tmp_path, monkeypatch)
    t1 = datetime(2026, 9, 13, 1, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(updater, "_resolve_tfs", lambda config=None: "")
    r1 = updater.run_update(now=t1)
    assert r1["status"] == "failed" and r1["last_error"] == "tfs_not_found"

    # Busy: lock held
    fd = updater._acquire_lock()
    try:
        r_busy = updater.run_update(now=t1)
        assert r_busy["status"] == "busy"
        assert r_busy["last_error"] == "tfs_not_found"
    finally:
        updater._release_lock(fd)

    # Disabled
    cfg = updater._load_config()
    cfg["enabled"] = False
    updater._save_config(cfg)
    r_disabled = updater.run_update(now=t1)
    assert r_disabled["status"] == "disabled"
    assert r_disabled["last_error"] == "tfs_not_found"

    # Persisted state still shows the failure
    st = updater.schedule_status()
    assert st["last_result"] == "failed"
    assert st["last_error"] == "tfs_not_found"
    assert st["last_failed_at"] == t1.isoformat()


def test_empty_plan_noop_does_not_create_backup_or_evict_real_backups(tmp_path, monkeypatch):
    _use_home(tmp_path, monkeypatch)
    last_real_run = ""
    for day in range(1, 4):
        skill = tmp_path / f"skills-{day}" / f"skill-{day}"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(str(day), encoding="utf-8")
        last_real_run, _ = updater._snapshot_plan(
            [{"name": f"skill-{day}", "path": str(skill)}],
            datetime(2026, 9, day, tzinfo=timezone.utc),
        )
    updater._state("updated", backup_run=last_real_run)
    monkeypatch.setattr(updater, "_resolve_tfs", lambda config=None: "/fake/tfs")
    monkeypatch.setattr(
        updater, "_exec",
        lambda args, timeout=updater.COMMAND_TIMEOUT, env=None: {
            "returncode": 0, "stdout": json.dumps({"skills": []}), "stderr": "",
        },
    )

    for day in range(4, 8):
        res = updater.run_update(now=datetime(2026, 9, day, 4, 0, tzinfo=timezone.utc))
        assert res["status"] == "noop"
        assert res["backup_run"] == last_real_run

    assert len(updater._complete_runs()) == 3
    assert updater._complete_runs()[0][0].name == last_real_run


def test_validate_plan_path_rejects_internal_system_and_traversal_targets(tmp_path, monkeypatch):
    _use_home(tmp_path, monkeypatch)
    bad_items = [
        {"name": "../escape", "path": str(tmp_path / "escape")},
        {"name": "a/b", "path": str(tmp_path / "a" / "b")},
        {"name": "alpha", "path": str(updater.BACKUP_ROOT / "alpha")},
        {"name": "alpha", "path": str(updater.TRANFU_HOME / "alpha")},
        {"name": "alpha", "path": str(updater.TFS_HOME / "alpha")},
        {"name": "hosts", "path": "/etc/hosts"},
        {"name": "bin", "path": "/usr/bin"},
        {"name": "db", "path": "/var/db"},
        {"name": Path.home().parent.name or "Users", "path": str(Path.home().parent)},
    ]
    for item in bad_items:
        try:
            updater._validate_plan_path(item, require_exists=False)
            raise AssertionError(f"expected ValueError for {item}")
        except ValueError:
            pass


def test_rollback_rejects_container_or_traversal_backup_field(tmp_path, monkeypatch):
    _use_home(tmp_path, monkeypatch)
    skill = tmp_path / "skills" / "alpha"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("live", encoding="utf-8")
    run_id, run_dir = updater._snapshot_plan(
        [{"name": "alpha", "path": str(skill)}],
        datetime(2026, 9, 14, tzinfo=timezone.utc),
    )
    manifest_path = run_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["items"][0]["backup"] = "items"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    rb = updater.rollback(run_id)
    assert rb["status"] == "rollback_failed"
    assert "backup_item_invalid" in rb["error"]
    assert rb["last_error"] == "rollback_failed"
    assert "backup_item_invalid" in rb["last_error_detail"]
    assert (skill / "SKILL.md").read_text(encoding="utf-8") == "live"


def test_new_tfs_plan_with_path_multi_runtime_and_hermes_profiles_backup_and_rollback(
    tmp_path, monkeypatch
):
    _root, tfs_home = _use_home(tmp_path, monkeypatch)
    claude_dir = tmp_path / ".claude" / "skills" / "alpha"
    codex_dir = tmp_path / ".agents" / "skills" / "alpha"
    hermes_default_dir = tmp_path / ".hermes" / "skills" / "tranfu" / "alpha"
    hermes_work_dir = tmp_path / ".hermes" / "profiles" / "work" / "skills" / "tranfu" / "alpha"
    targets = [
        (claude_dir, "claude-old", "claude-new"),
        (codex_dir, "codex-old", "codex-new"),
        (hermes_default_dir, "hermes-default-old", "hermes-default-new"),
        (hermes_work_dir, "hermes-work-old", "hermes-work-new"),
    ]
    for d, old_val, _new_val in targets:
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(old_val, encoding="utf-8")
    tfs_home.mkdir(parents=True)
    updater.TFS_REGISTRY.write_text('{"version":1,"entries":[]}', encoding="utf-8")

    def fake_exec(args, timeout=updater.COMMAND_TIMEOUT, env=None):
        if args[1:] == ["update", "--skills-only", "--check-only", "--json"]:
            return {
                "returncode": 0,
                "stdout": json.dumps({
                    "skills": [
                        {"name": "alpha", "runtime": "claude-code", "scope": "user",
                         "path": str(claude_dir), "status": "outdated"},
                        {"name": "alpha", "runtime": "codex", "scope": "user",
                         "path": str(codex_dir), "status": "outdated"},
                        {"name": "alpha", "runtime": "hermes", "scope": "user",
                         "path": str(hermes_default_dir), "status": "outdated"},
                        {"name": "alpha", "runtime": "hermes", "scope": "profile:work",
                         "path": str(hermes_work_dir), "status": "outdated"},
                    ]
                }),
                "stderr": "",
            }
        if args[1:] == ["update", "--skills-only", "--json"]:
            for d, _old_val, new_val in targets:
                (d / "SKILL.md").write_text(new_val, encoding="utf-8")
            return {
                "returncode": 0,
                "stdout": json.dumps({
                    "skills": [
                        {"name": "alpha", "runtime": "claude-code", "status": "updated"},
                        {"name": "alpha", "runtime": "codex", "status": "updated"},
                        {"name": "alpha", "runtime": "hermes", "scope": "user", "status": "updated"},
                        {"name": "alpha", "runtime": "hermes", "scope": "profile:work", "status": "updated"},
                    ]
                }),
                "stderr": "",
            }
        raise AssertionError(args)

    monkeypatch.setattr(updater, "_resolve_tfs", lambda config=None: "/fake/tfs")
    monkeypatch.setattr(updater, "_exec", fake_exec)

    res = updater.run_update(now=datetime(2026, 9, 15, 4, 0, tzinfo=timezone.utc))
    assert res["status"] == "updated"
    manifest = json.loads(
        (updater.BACKUP_ROOT / res["backup_run"] / "manifest.json").read_text(encoding="utf-8")
    )
    backed = {item["path"] for item in manifest["items"] if item["status"] == "copied"}
    assert backed == {str(d) for d, _, _ in targets}

    rb = updater.rollback(res["backup_run"])
    assert rb["status"] == "rollback_completed"
    for d, old_val, _new_val in targets:
        assert (d / "SKILL.md").read_text(encoding="utf-8") == old_val


def test_tfs_stderr_json_and_timeout_surface_in_last_error_detail(tmp_path, monkeypatch):
    _use_home(tmp_path, monkeypatch)
    monkeypatch.setattr(updater, "_resolve_tfs", lambda config=None: "/fake/tfs")

    # 1. Structured TfsError JSON on stderr
    monkeypatch.setattr(
        updater, "_exec",
        lambda args, timeout=updater.COMMAND_TIMEOUT, env=None: {
            "returncode": 1,
            "stdout": "",
            "stderr": json.dumps({"error": "network_error", "message": "VPN unreachable"}),
        },
    )
    r1 = updater.run_update(now=datetime(2026, 9, 16, 1, 0, tzinfo=timezone.utc))
    assert r1["status"] == "failed"
    assert r1["last_error"] == "update_plan_failed"
    assert "network_error" in r1["last_error_detail"]
    assert "VPN unreachable" in r1["last_error_detail"]
    st1 = updater.schedule_status()
    assert st1["last_error"] == "update_plan_failed"
    assert "VPN unreachable" in st1["last_error_detail"]
    assert st1["failed_skills"] == []

    # 2. Timeout
    monkeypatch.setattr(
        updater, "_exec",
        lambda args, timeout=updater.COMMAND_TIMEOUT, env=None: {
            "returncode": 124,
            "stdout": "",
            "stderr": "command_timeout",
        },
    )
    r2 = updater.run_update(now=datetime(2026, 9, 16, 2, 0, tzinfo=timezone.utc))
    assert r2["last_error"] == "update_plan_failed"
    assert r2["last_error_detail"] == "command_timeout"

    # 3. Clean retry clears last_error_detail
    monkeypatch.setattr(
        updater, "_exec",
        lambda args, timeout=updater.COMMAND_TIMEOUT, env=None: {
            "returncode": 0, "stdout": json.dumps({"skills": []}), "stderr": "",
        },
    )
    r3 = updater.run_update(now=datetime(2026, 9, 16, 3, 0, tzinfo=timezone.utc))
    assert r3["status"] == "noop"
    st3 = updater.schedule_status()
    assert st3["last_error"] == ""
    assert st3["last_error_detail"] == ""
    assert st3["failed_skills"] == []


def test_completed_with_errors_exposes_bounded_failed_skills_and_detail(tmp_path, monkeypatch):
    _use_home(tmp_path, monkeypatch)
    monkeypatch.setattr(updater, "_resolve_tfs", lambda config=None: "/fake/tfs")
    failed_items = [
        {"name": f"skill-{i}", "runtime": "codex", "scope": {"kind": "user"},
         "status": "failed", "error": f"download_failed_{i}"}
        for i in range(12)
    ]

    def partial_exec(args, timeout=updater.COMMAND_TIMEOUT, env=None):
        if "--check-only" in args:
            return {"returncode": 0, "stdout": json.dumps({"skills": []}), "stderr": ""}
        return {
            "returncode": 0,
            "stdout": json.dumps({
                "skills": [{"name": "ok-skill", "runtime": "claude-code", "status": "updated"}]
                + failed_items,
            }),
            "stderr": "",
        }

    monkeypatch.setattr(updater, "_exec", partial_exec)
    r1 = updater.run_update(now=datetime(2026, 9, 17, 1, 0, tzinfo=timezone.utc))
    assert r1["status"] == "completed_with_errors"
    assert r1["last_error"] == "partial_update_failed"
    assert len(r1["failed_skills"]) == updater.MAX_FAILED_SKILLS
    assert r1["failed_skills"][0] == {
        "name": "skill-0",
        "runtime": "codex",
        "scope": "user",
        "error": "download_failed_0",
    }
    assert "skill-0(codex): download_failed_0" in r1["last_error_detail"]
    assert len(r1["last_error_detail"]) <= 240

    st = updater.schedule_status()
    assert st["last_error"] == "partial_update_failed"
    assert len(st["failed_skills"]) == updater.MAX_FAILED_SKILLS
    assert "skill-0(codex): download_failed_0" in st["last_error_detail"]


def test_rollback_failed_updates_last_error_over_prior_update_failure(tmp_path, monkeypatch):
    _use_home(tmp_path, monkeypatch)
    monkeypatch.setattr(updater, "_resolve_tfs", lambda config=None: "")
    t1 = datetime(2026, 9, 18, 1, 0, tzinfo=timezone.utc)
    r1 = updater.run_update(now=t1)
    assert r1["last_error"] == "tfs_not_found"

    rb = updater.rollback("nonexistent-run")
    assert rb["status"] == "rollback_failed"
    assert rb["last_error"] == "rollback_failed"
    assert rb["last_error_detail"] == "backup_not_found"
    assert rb["last_failed_at"]

    st = updater.schedule_status()
    assert st["last_result"] == "rollback_failed"
    assert st["last_error"] == "rollback_failed"
    assert st["last_error_detail"] == "backup_not_found"
    assert st["last_failed_at"] == rb["last_failed_at"]

    # Subsequent successful rollback clears prior rollback_failed error
    skill = tmp_path / "skills" / "alpha"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("v1", encoding="utf-8")
    run_id, _ = updater._snapshot_plan(
        [{"name": "alpha", "path": str(skill)}],
        datetime(2026, 9, 18, 2, 0, tzinfo=timezone.utc),
    )
    (skill / "SKILL.md").write_text("v2", encoding="utf-8")
    rb_ok = updater.rollback(run_id)
    assert rb_ok["status"] == "rollback_completed"
    st_ok = updater.schedule_status()
    assert st_ok["last_result"] == "rollback_completed"
    assert st_ok["last_error"] == ""
    assert st_ok["last_error_detail"] == ""


def test_non_string_json_error_field_does_not_crash_update_failure(tmp_path, monkeypatch):
    _use_home(tmp_path, monkeypatch)
    monkeypatch.setattr(updater, "_resolve_tfs", lambda config=None: "/fake/tfs")

    for payload in (
        {"error": {"code": "E_NET"}, "message": "VPN unreachable"},
        {"error": 500, "message": "upstream 500"},
        {"error": True, "message": "boolean error"},
    ):
        assert updater._extract_json_error(json.dumps(payload)) == payload["message"]

    def failing_update_exec(args, timeout=updater.COMMAND_TIMEOUT, env=None):
        if "--check-only" in args:
            return {"returncode": 0, "stdout": json.dumps({"skills": []}), "stderr": ""}
        return {
            "returncode": 1,
            "stdout": "",
            "stderr": json.dumps({"error": {"code": "E_NET"}, "message": "VPN unreachable"}),
        }

    monkeypatch.setattr(updater, "_exec", failing_update_exec)
    res = updater.run_update(now=datetime(2026, 9, 20, 1, 0, tzinfo=timezone.utc))
    assert res["status"] == "failed"
    assert res["last_error"] == "update_failed"
    assert res["last_error_detail"] == "VPN unreachable"
    st = updater.schedule_status()
    assert st["last_error"] == "update_failed"
    assert st["last_error_detail"] == "VPN unreachable"


def test_failed_snapshot_cleans_up_incomplete_dir_and_prune_removes_stale_orphans(
    tmp_path, monkeypatch
):
    _use_home(tmp_path, monkeypatch)
    good = tmp_path / "skills" / "alpha"
    good.mkdir(parents=True)
    (good / "SKILL.md").write_text("v1", encoding="utf-8")

    # Mid-backup failure on second item must remove incomplete run_dir
    try:
        updater._snapshot_plan(
            [
                {"name": "alpha", "path": str(good)},
                {"name": "hosts", "path": "/etc/hosts"},
            ],
            datetime(2026, 9, 19, 1, 0, tzinfo=timezone.utc),
        )
        raise AssertionError("expected backup_failed")
    except RuntimeError as exc:
        assert str(exc) == "backup_failed"
        assert "forbidden_target" in getattr(exc, "detail", "")

    assert not updater.BACKUP_ROOT.exists() or list(updater.BACKUP_ROOT.iterdir()) == []

    # _prune_backups removes stale (>30m) incomplete/malformed dirs, keeps fresh ones
    updater.BACKUP_ROOT.mkdir(parents=True, exist_ok=True)
    stale_dir = updater.BACKUP_ROOT / "20260919T000000Z"
    fresh_dir = updater.BACKUP_ROOT / "20260919T020000Z"
    stale_dir.mkdir()
    fresh_dir.mkdir()
    (stale_dir / "manifest.json").write_text('{"schema":1,"complete":false}', encoding="utf-8")
    (fresh_dir / "manifest.json").write_text('{"schema":1,"complete":false}', encoding="utf-8")
    now_ts = 2_000_000_000.0
    os.utime(stale_dir, (now_ts - updater.LOCK_STALE_SECONDS - 60, now_ts - updater.LOCK_STALE_SECONDS - 60))
    os.utime(fresh_dir, (now_ts - 60, now_ts - 60))

    updater._prune_backups(now_ts=now_ts)
    assert not stale_dir.exists()
    assert fresh_dir.exists()
