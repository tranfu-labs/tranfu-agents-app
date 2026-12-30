"""服务端批量事件采集 POST /v1/events/batch 全分支回归测试。"""
import json
import pytest

from conftest import ev, set_ingest_clock


def _event_rows(app_mod, session_id):
    with app_mod.db() as conn:
        return [dict(row) for row in conn.execute(
            "SELECT id,recv,last_seen,status,current_step,source,input,output "
            "FROM events WHERE session_id=? ORDER BY id",
            (session_id,),
        )]


def test_single_event_non_object_json_returns_400(client):
    r1 = client.post("/v1/events", content=b"[1, 2, 3]",
                     headers={"content-type": "application/json"})
    r2 = client.post("/v1/events", content=b"null",
                     headers={"content-type": "application/json"})
    assert r1.status_code == 400
    assert r2.status_code == 400


def test_batch_request_level_validation(client, app_mod):
    # 401 when INGEST_KEY is required
    app_mod.INGEST_KEY = "secret-key"
    r = client.post("/v1/events/batch", json={"events": []})
    assert r.status_code == 401

    hdr = {"X-TF-Key": "secret-key"}
    # 413 oversized body (> 1 MiB)
    big = b'{"events":[]}' + b" " * (1024 * 1024)
    r = client.post("/v1/events/batch", content=big,
                    headers={**hdr, "content-type": "application/json"})
    assert r.status_code == 413

    # 400 invalid JSON
    r = client.post("/v1/events/batch", content=b"{bad",
                    headers={**hdr, "content-type": "application/json"})
    assert r.status_code == 400

    # 400 non-object / events not a list
    assert client.post("/v1/events/batch", json=[1, 2], headers=hdr).status_code == 400
    assert client.post("/v1/events/batch", json={"events": {}}, headers=hdr).status_code == 400
    assert client.post("/v1/events/batch", json={}, headers=hdr).status_code == 400

    # 400 > MAX_BATCH_EVENTS (100)
    too_many = [
        {"operator": "alice", "runtime": "codex", "session_id": f"s{i}", "status": "running"}
        for i in range(101)
    ]
    assert client.post("/v1/events/batch", json={"events": too_many}, headers=hdr).status_code == 400

    # 200 empty list
    import server.routes.board as board
    rev_before = board._state_revision()
    r = client.post("/v1/events/batch", json={"events": []}, headers=hdr)
    assert r.status_code == 200
    assert r.json() == {"ok": True, "accepted": 0, "rejected": 0, "results": []}
    assert board._state_revision() == rev_before


def test_batch_mixed_valid_invalid_and_savepoint_403_isolation(client, app_mod, monkeypatch):
    app_mod.INGEST_KEY = "k1"
    app_mod.REQUIRE_TOKEN = True
    set_ingest_clock(
        monkeypatch,
        "2026-06-12T00:00:00+00:00",
        "2026-06-12T00:00:05+00:00",
        "2026-06-12T00:00:10+00:00",
        "2026-06-12T00:00:15+00:00",
    )
    enr = client.post("/v1/enroll", json={"operator": "alice"}, headers={"X-TF-Key": "k1"})
    alice_tok = enr.json()["token"]

    payload = {
        "events": [
            # 0: valid alice event
            {"operator": "alice", "runtime": "codex", "session_id": "s1",
             "status": "running", "current_step": "step1"},
            # 1: non-dict JSON -> 400
            "not-an-object",
            # 2: missing required fields -> 400
            {"operator": "alice", "runtime": "codex"},
            # 3: skill without session_id -> accepted skill_ignored
            {"operator": "alice", "runtime": "codex", "status": "running", "skill": "my-skill"},
            # 4: wrong operator for alice's token -> 403, SAVEPOINT rolls back bob's identity
            {"operator": "bob-impersonated", "runtime": "codex", "session_id": "s-bob",
             "status": "running", "current_step": "evil"},
            # 5: valid alice event after 403 -> still succeeds
            {"operator": "alice", "runtime": "codex", "session_id": "s1",
             "status": "done", "current_step": "finished"},
        ]
    }
    r = client.post(
        "/v1/events/batch",
        json=payload,
        headers={"X-TF-Key": "k1", "X-TF-Token": alice_tok},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["accepted"] == 3
    assert body["rejected"] == 3
    assert body["results"][0]["ok"] is True and body["results"][0]["logged"] is True
    assert body["results"][1]["ok"] is False and body["results"][1]["status"] == 400
    assert body["results"][2]["ok"] is False and body["results"][2]["status"] == 400
    assert body["results"][3] == {
        "index": 3, "ok": True, "logged": False, "skill_ignored": True,
    }
    assert body["results"][4]["ok"] is False and body["results"][4]["status"] == 403
    assert body["results"][5]["ok"] is True and body["results"][5]["logged"] is True

    # Verify SAVEPOINT rolled back bob-impersonated from events AND identities
    assert _event_rows(app_mod, "s-bob") == []
    with app_mod.db() as conn:
        bob_id = conn.execute(
            "SELECT * FROM identities WHERE norm='bob-impersonated'",
        ).fetchone()
        assert bob_id is None
    rows = _event_rows(app_mod, "s1")
    assert [(row["status"], row["current_step"]) for row in rows] == [
        ("running", "step1"),
        ("done", "finished"),
    ]


def test_batch_in_tx_dedup_pending_overlay_resume_and_semantic_writes(
        client, app_mod, monkeypatch):
    app_mod.HEARTBEAT_BATCH_SECONDS = 3600
    set_ingest_clock(
        monkeypatch,
        "2026-06-12T00:00:00+00:00",  # 0: insert s-dedup running/work
        "2026-06-12T00:01:00+00:00",  # 1: same_state -> pending_overlay = 00:01
        "2026-06-12T00:02:00+00:00",  # 2: same_state -> pending_overlay = 00:02
        "2026-06-12T00:05:01+00:00",  # 3: gap > 180s -> persist 00:02, insert heartbeat_resume
        "2026-06-12T00:06:00+00:00",  # 4: same_state -> pending_overlay = 00:06
        "2026-06-12T00:06:30+00:00",  # 5: same_state + skill -> immediate write, drop pending
        "2026-06-12T00:07:00+00:00",  # 6: same_state pure heartbeat -> pending_overlay = 00:07
    )
    events = [
        {"operator": "alice", "runtime": "codex", "session_id": "s-dedup",
         "status": "running", "current_step": "work"},
        {"operator": "alice", "runtime": "codex", "session_id": "s-dedup",
         "status": "running", "current_step": "work"},
        {"operator": "alice", "runtime": "codex", "session_id": "s-dedup",
         "status": "running", "current_step": "work"},
        {"operator": "alice", "runtime": "codex", "session_id": "s-dedup",
         "status": "running", "current_step": "work"},
        {"operator": "alice", "runtime": "codex", "session_id": "s-dedup",
         "status": "running", "current_step": "work"},
        {"operator": "alice", "runtime": "codex", "session_id": "s-dedup",
         "status": "running", "current_step": "work", "skill": "alpha-skill"},
        {"operator": "alice", "runtime": "codex", "session_id": "s-dedup",
         "status": "running", "current_step": "work"},
    ]
    r = client.post("/v1/events/batch", json={"events": events})
    assert r.status_code == 200
    res = r.json()
    assert res["accepted"] == 7 and res["rejected"] == 0
    assert [x.get("logged", False) for x in res["results"]] == [
        True, False, False, True, False, False, False,
    ]

    rows = _event_rows(app_mod, "s-dedup")
    assert len(rows) == 2
    assert rows[0]["last_seen"] == "2026-06-12T00:02:00+00:00"
    assert rows[0]["source"] == "heartbeat"
    assert rows[1]["recv"] == "2026-06-12T00:05:01+00:00"
    assert rows[1]["last_seen"] == "2026-06-12T00:06:30+00:00"
    assert rows[1]["source"] == "heartbeat_resume"

    # Latest pure heartbeat at 00:07 is in global _heartbeat_pending
    assert app_mod._heartbeat_pending == {rows[1]["id"]: "2026-06-12T00:07:00+00:00"}

    with app_mod.db() as conn:
        skills = conn.execute(
            "SELECT skill, mode FROM skill_uses WHERE session_id='s-dedup'",
        ).fetchall()
        assert [(s["skill"], s["mode"]) for s in skills] == [("alpha-skill", "used")]


def test_batch_profile_shim_version_sensitive_gate_and_synthetic_heartbeat(
        client, app_mod, monkeypatch):
    app_mod.READ_AUTH_OK = False
    app_mod.HEARTBEAT_BATCH_SECONDS = 3600
    set_ingest_clock(
        monkeypatch,
        "2026-06-12T00:00:00+00:00",  # 0: real prompt + profile + shim_version + sensitive input
        "2026-06-12T00:01:00+00:00",  # 1: synthetic turn heartbeat (accepted)
        "2026-06-12T00:02:00+00:00",  # 2: done
        "2026-06-12T00:03:00+00:00",  # 3: synthetic turn heartbeat after done (ignored)
    )
    events = [
        {
            "operator": "alice", "runtime": "claude-code", "session_id": "s-syn",
            "status": "running", "current_step": "prompt",
            "shim_version": "sv-1",
            "models": ["claude-opus"],
            "skills": {"local": [{"name": "local-s1"}]},
            "input": "secret-prompt",
            "instructions": "secret-sys",
        },
        {
            "operator": "alice", "runtime": "claude-code", "session_id": "s-syn",
            "status": "running", "current_step": "turn heartbeat",
        },
        {
            "operator": "alice", "runtime": "claude-code", "session_id": "s-syn",
            "status": "done", "current_step": "turn end",
        },
        {
            "operator": "alice", "runtime": "claude-code", "session_id": "s-syn",
            "status": "running", "current_step": "turn heartbeat",
        },
    ]
    r = client.post("/v1/events/batch", json={"events": events})
    assert r.status_code == 200
    res = r.json()["results"]
    assert res[0]["logged"] is True
    assert res[1]["logged"] is True
    assert res[2]["logged"] is True
    assert res[3]["ignored"] is True and res[3]["reason"] == "terminal_session"

    rows = _event_rows(app_mod, "s-syn")
    assert len(rows) == 3
    assert rows[0]["input"] is None  # stripped by READ_AUTH_OK=False
    with app_mod.db() as conn:
        sv = conn.execute("SELECT shim_version FROM agent_shim_versions").fetchone()
        assert sv["shim_version"] == "sv-1"
        prof = json.loads(conn.execute("SELECT json FROM profiles").fetchone()["json"])
        assert "instructions" not in prof
        assert prof["models"] == ["claude-opus"]


def test_batch_commit_failure_rolls_back_inserts_and_does_not_mutate_pending_map(
        client, app_mod, monkeypatch):
    import server.routes.ingest as ingest

    app_mod.HEARTBEAT_BATCH_SECONDS = 3600
    set_ingest_clock(
        monkeypatch,
        "2026-06-12T00:00:00+00:00",
        "2026-06-12T00:01:00+00:00",
        "2026-06-12T00:01:05+00:00",
    )
    ev(client, session_id="s-atomic", current_step="same")
    assert app_mod._heartbeat_pending == {}

    real_db = ingest.db

    class CommitFailConn:
        def __init__(self, inner):
            self._inner = inner

        def execute(self, *args, **kwargs):
            return self._inner.execute(*args, **kwargs)

        def commit(self):
            raise RuntimeError("disk full")

        def rollback(self):
            return self._inner.rollback()

        def close(self):
            self._inner.close()

    monkeypatch.setattr(ingest, "db", lambda: CommitFailConn(real_db()))

    with pytest.raises(RuntimeError, match="disk full"):
        client.post("/v1/events/batch", json={"events": [
            {"operator": "alice", "runtime": "codex", "session_id": "s-atomic",
             "status": "running", "current_step": "same"},
            {"operator": "alice", "runtime": "codex", "session_id": "s-atomic-new",
             "status": "running", "current_step": "real-insert"},
        ]})

    assert app_mod._heartbeat_pending == {}
    assert _event_rows(app_mod, "s-atomic-new") == []


def test_batch_non_string_poison_pills_and_malformed_profile_skills(client, app_mod):
    # Single endpoint also returns 400 instead of 500
    assert client.post("/v1/events", json={
        "operator": 123, "runtime": "codex", "session_id": "s1", "status": "running",
    }).status_code == 400
    assert client.post("/v1/events", json={
        "operator": "alice", "runtime": "codex", "session_id": "s1",
        "status": "running", "task": {"bad": 1},
    }).status_code == 400

    payload = {
        "events": [
            # 0: non-string required operator -> 400
            {"operator": 123, "runtime": "codex", "session_id": "p0", "status": "running"},
            # 1: non-string session_id -> 400
            {"operator": "alice", "runtime": "codex", "session_id": 456, "status": "running"},
            # 2: non-string optional scalar task -> 400
            {"operator": "alice", "runtime": "codex", "session_id": "p2",
             "status": "running", "task": {"bad": 1}},
            # 3: non-string shim_version -> 400
            {"operator": "alice", "runtime": "codex", "session_id": "p3",
             "status": "running", "shim_version": ["v1"]},
            # 4: valid event with malformed nested profile.skills -> 200, only valid string skills recorded
            {"operator": "alice", "runtime": "codex", "session_id": "good-prof",
             "status": "running", "current_step": "work",
             "skills": {
                 "local": 999,
                 "cross": [{"name": 42}, None, ["nested"], {"name": "valid-skill"}, "plain-skill"],
             }},
            # 5: valid event after poison pills -> 200
            {"operator": "alice", "runtime": "codex", "session_id": "good-after",
             "status": "done", "current_step": "ok"},
        ],
    }
    r = client.post("/v1/events/batch", json=payload)
    assert r.status_code == 200
    body = r.json()
    assert body["accepted"] == 2
    assert body["rejected"] == 4
    for idx in (0, 1, 2, 3):
        assert body["results"][idx]["ok"] is False
        assert body["results"][idx]["status"] == 400
    assert body["results"][4]["ok"] is True and body["results"][4]["logged"] is True
    assert body["results"][5]["ok"] is True and body["results"][5]["logged"] is True

    assert len(_event_rows(app_mod, "good-prof")) == 1
    assert len(_event_rows(app_mod, "good-after")) == 1
    with app_mod.db() as conn:
        seen = {row["name"] for row in conn.execute("SELECT name FROM skills_seen")}
        assert seen == {"valid-skill", "plain-skill"}


def test_batch_clears_preexisting_global_pending_on_transition_and_resume(
        client, app_mod, monkeypatch):
    app_mod.HEARTBEAT_BATCH_SECONDS = 3600
    set_ingest_clock(
        monkeypatch,
        "2026-06-12T00:00:00+00:00",  # pre: s-pre-trans insert
        "2026-06-12T00:01:00+00:00",  # pre: s-pre-trans pure heartbeat -> global pending
        "2026-06-12T00:00:00+00:00",  # pre: s-pre-resume insert
        "2026-06-12T00:01:00+00:00",  # pre: s-pre-resume pure heartbeat -> global pending
        "2026-06-12T00:02:00+00:00",  # batch 0: s-pre-trans status transition -> done
        "2026-06-12T00:05:00+00:00",  # batch 1: s-pre-resume gap > 180s -> heartbeat_resume
    )
    ev(client, session_id="s-pre-trans", status="running", current_step="work")
    ev(client, session_id="s-pre-trans", status="running", current_step="work")
    ev(client, session_id="s-pre-resume", status="running", current_step="work")
    ev(client, session_id="s-pre-resume", status="running", current_step="work")

    trans_eid = _event_rows(app_mod, "s-pre-trans")[0]["id"]
    resume_eid = _event_rows(app_mod, "s-pre-resume")[0]["id"]
    assert app_mod._heartbeat_pending == {
        trans_eid: "2026-06-12T00:01:00+00:00",
        resume_eid: "2026-06-12T00:01:00+00:00",
    }

    r = client.post("/v1/events/batch", json={"events": [
        {"operator": "alice", "runtime": "codex", "session_id": "s-pre-trans",
         "status": "done", "current_step": "finished"},
        {"operator": "alice", "runtime": "codex", "session_id": "s-pre-resume",
         "status": "running", "current_step": "work"},
    ]})
    assert r.status_code == 200
    assert r.json()["accepted"] == 2
    # Both pre-existing pending entries must be persisted and cleared from global map
    assert app_mod._heartbeat_pending == {}

    trans_rows = _event_rows(app_mod, "s-pre-trans")
    assert len(trans_rows) == 2
    assert trans_rows[0]["last_seen"] == "2026-06-12T00:01:00+00:00"
    assert trans_rows[1]["status"] == "done"

    resume_rows = _event_rows(app_mod, "s-pre-resume")
    assert len(resume_rows) == 2
    assert resume_rows[0]["last_seen"] == "2026-06-12T00:01:00+00:00"
    assert resume_rows[1]["source"] == "heartbeat_resume"
