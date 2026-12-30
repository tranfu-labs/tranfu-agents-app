"""ingest 域路由(对应 openspec/specs/ingest/spec.md)。

- POST /v1/enroll       — admin 签发 per-operator token
- POST /v1/events       — 单条心跳事件采集
- POST /v1/events/batch — 批量心跳事件采集

注:DELETE /v1/events(legacy 兼容路径)归属 admin 域,见 server/routes/admin.py。
"""
import json
import secrets
import threading
import time
from contextlib import closing
from datetime import timedelta, timezone

from fastapi import APIRouter, Header, HTTPException, Request

from server.config import ACTIVE_ST, STALE_SECONDS, TURN_HEARTBEAT_STEPS
from server.db import _audit, _clip, _maybe_prune, _parse, _sha, db, now_iso, now_utc, stats_day_for
from server.identity import canon_operator, verify_operator
from server.profile import _skill_mode, _skill_names, _skill_use_name
from server.security import (
    _client_host, _rate_register_failure, _rate_register_success, _rate_retry_after,
    check_auth,
)

router = APIRouter()

_heartbeat_pending_lock = threading.Lock()
_heartbeat_pending = {}
_heartbeat_thread_started = False


def _mark_state_dirty():
    from server.routes.board import mark_state_dirty
    mark_state_dirty()


def _heartbeat_batch_seconds():
    from server import app
    try:
        return max(0.0, float(app.HEARTBEAT_BATCH_SECONDS))
    except Exception:  # pragma: no cover
        return 15.0


def _heartbeat_max_silence_seconds():
    from server import app
    try:
        return max(60.0, float(app.HEARTBEAT_MAX_SILENCE_SECONDS))
    except Exception:  # pragma: no cover
        return 14400.0


def _start_heartbeat_flush_thread():
    global _heartbeat_thread_started
    with _heartbeat_pending_lock:
        if _heartbeat_thread_started:
            return
        _heartbeat_thread_started = True
    t = threading.Thread(target=_heartbeat_flush_loop, name="tf-heartbeat-flush", daemon=True)
    t.start()


def _heartbeat_flush_loop():
    while True:
        interval = _heartbeat_batch_seconds()
        time.sleep(interval if interval > 0 else 1.0)
        if interval > 0:
            try:
                flush_heartbeat_batch()
            except Exception:
                # A transient SQLite failure must not kill the only flush
                # thread. The atomic flush path leaves pending intact to retry.
                continue


def _bounded_heartbeat(last_seen, ceiling=None):
    if not ceiling:
        return last_seen
    try:
        return ceiling if _parse(last_seen) > _parse(ceiling) else last_seen
    except (AttributeError, TypeError, ValueError):
        return last_seen


def _queue_heartbeat(event_id, last_seen, ceiling=None):
    if _heartbeat_batch_seconds() <= 0:
        return False
    _start_heartbeat_flush_thread()
    event_id = int(event_id)
    last_seen = _bounded_heartbeat(last_seen, ceiling)
    with _heartbeat_pending_lock:
        current = _heartbeat_pending.get(event_id)
        _heartbeat_pending[event_id] = (
            _latest_heartbeat(current, last_seen) or current or last_seen
        )
    return True


def _pending_heartbeat(event_id):
    if event_id is None:
        return None
    with _heartbeat_pending_lock:
        return _heartbeat_pending.get(int(event_id))


def _effective_pending(event_id, pending_overlay=None):
    if event_id is None:
        return None
    eid = int(event_id)
    if pending_overlay is not None and eid in pending_overlay:
        return pending_overlay[eid]
    return _pending_heartbeat(eid)


def _commit_pending_overlay(pending_overlay):
    if not pending_overlay:
        return
    with _heartbeat_pending_lock:
        for event_id, value in pending_overlay.items():
            if value is None:
                _heartbeat_pending.pop(event_id, None)
            else:
                current = _heartbeat_pending.get(event_id)
                _heartbeat_pending[event_id] = (
                    _latest_heartbeat(current, value) or current or value
                )


def _latest_heartbeat(*values):
    """Return the latest parseable timestamp without letting a stale value win."""
    latest_value = None
    latest_dt = None
    for value in values:
        if not value:
            continue
        try:
            parsed = _parse(value)
        except (AttributeError, TypeError, ValueError):
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        if latest_dt is None or parsed > latest_dt:
            latest_value = value
            latest_dt = parsed
    return latest_value


def _last_confirmed_heartbeat(last, pending_overlay=None):
    return _latest_heartbeat(
        last["last_seen"], last["recv"], last["ts"],
        _effective_pending(last["id"], pending_overlay),
    )


def _persist_pending_heartbeat(conn, last, pending_overlay=None):
    """Stage a newer pending endpoint in SQLite before a successor row is inserted."""
    if last is None:
        return None
    pending = _effective_pending(last["id"], pending_overlay)
    if not pending:
        return None
    stored = _latest_heartbeat(last["last_seen"], last["recv"], last["ts"])
    if _latest_heartbeat(stored, pending) == pending and pending != stored:
        conn.execute("UPDATE events SET last_seen=? WHERE id=?", (pending, last["id"]))
    return pending


def _heartbeat_gap_exceeded(confirmed, recv_dt):
    """True when a same-state report resumes after the confirmed live segment."""
    if not confirmed:
        return False
    try:
        confirmed_dt = _parse(confirmed)
        if confirmed_dt.tzinfo is None:
            confirmed_dt = confirmed_dt.replace(tzinfo=timezone.utc)
        return (recv_dt - confirmed_dt).total_seconds() > STALE_SECONDS
    except (AttributeError, TypeError, ValueError):
        return False


def _is_turn_heartbeat(status, step):
    return status == "running" and str(step or "") in TURN_HEARTBEAT_STEPS


def _turn_heartbeat_window(conn, op, rt, ag, sid, recv_dt):
    """Return (deadline_iso, ignore_reason) for a synthetic heartbeat.

    The trusted anchor deliberately ignores every distributed synthetic name.
    This protects already-running old daemons without waiting for client updates.
    """
    placeholders = ",".join("?" for _ in TURN_HEARTBEAT_STEPS)
    trusted = conn.execute(f"""SELECT status,COALESCE(recv,ts) trusted_time FROM events
        WHERE operator=? AND runtime=? AND COALESCE(agent,runtime)=? AND session_id=?
          AND NOT (status='running' AND COALESCE(current_step,'') IN ({placeholders}))
        ORDER BY id DESC LIMIT 1""",
        (op, rt, ag, sid, *sorted(TURN_HEARTBEAT_STEPS)),
    ).fetchone()
    if not trusted:
        return None, "no_trusted_activity"
    if trusted["status"] not in ACTIVE_ST:
        return None, "terminal_session"
    try:
        anchor = _parse(trusted["trusted_time"])
        if anchor.tzinfo is None:
            anchor = anchor.replace(tzinfo=timezone.utc)
        deadline = anchor + timedelta(seconds=_heartbeat_max_silence_seconds())
    except (AttributeError, TypeError, ValueError):
        return None, "invalid_trusted_activity"
    if recv_dt > deadline:
        return deadline.isoformat(), "activity_deadline"
    return deadline.isoformat(), None


def flush_heartbeat_batch():
    from server import app
    with app._lock:
        with _heartbeat_pending_lock:
            batch = dict(_heartbeat_pending)
        if not batch:
            return 0
        with closing(db()) as conn:
            conn.executemany(
                """UPDATE events SET last_seen=? WHERE id=? AND
                   (last_seen IS NULL OR julianday(last_seen) IS NULL
                    OR julianday(?) >= julianday(last_seen))""",
                [(last_seen, event_id, last_seen)
                 for event_id, last_seen in sorted(batch.items())],
            )
            conn.commit()
        with _heartbeat_pending_lock:
            for event_id, last_seen in batch.items():
                if _heartbeat_pending.get(event_id) == last_seen:
                    _heartbeat_pending.pop(event_id, None)
    _mark_state_dirty()
    return len(batch)


# ---------------------------------------------------------------- enroll (§4)
@router.post("/v1/enroll")
async def enroll(request: Request, x_tf_key: str = Header(default="")):
    """Admin issues a per-operator token. Guarded by the team write key.
    The plaintext token is returned ONCE; the server stores only its sha256."""
    from server import app  # 延迟读全局 _lock
    # 签发持久 token 的写侧钥匙值得保护:与管理接口同类的按 IP 限流(独立 bucket)。
    ip = _client_host(request)
    retry = _rate_retry_after("enroll", ip)
    if retry is not None:
        raise HTTPException(status_code=429, detail="too many attempts",
                            headers={"Retry-After": str(retry)})
    try:
        check_auth(x_tf_key)
    except HTTPException:
        _, retry = _rate_register_failure("enroll", ip)
        if retry is not None:
            raise HTTPException(status_code=429, detail="too many attempts",
                                headers={"Retry-After": str(retry)})
        raise
    _rate_register_success("enroll", ip)
    body = await request.json()
    raw_op = (body.get("operator") or "").strip()
    if not raw_op:
        raise HTTPException(400, "operator required")
    token = "ttk_" + secrets.token_urlsafe(24)
    with app._lock, closing(db()) as conn:
        operator = canon_operator(conn, raw_op, now_iso())   # bind token to canonical identity
        conn.execute("""INSERT INTO operators(operator,token_hash,created) VALUES(?,?,?)
          ON CONFLICT(operator) DO UPDATE SET token_hash=excluded.token_hash,created=excluded.created""",
          (operator, _sha(token), now_iso()))
        conn.commit()
    return {"operator": operator, "token": token,
            "note": "保存到 TF_TOKEN，仅此一次可见"}


# ---------------------------------------------------------------- ingest
def _prepare_event(e, read_auth_ok):
    """Validate and normalize one raw event object before taking DB locks."""
    from server.config import MAX_CONTENT, MAX_META, PROFILE_KEYS, SENSITIVE_KEYS
    if not isinstance(e, dict):
        raise HTTPException(400, "event must be a JSON object")
    for k in ("operator", "runtime", "status"):
        v = e.get(k)
        if not isinstance(v, str) or not v.strip():
            raise HTTPException(400, "operator, runtime, session_id, status are required")
    skill_name = _skill_use_name(e.get("skill"))
    skill_mode = _skill_mode(e.get("skill_mode"))
    sid_raw = e.get("session_id")
    if sid_raw is not None and not isinstance(sid_raw, str):
        raise HTTPException(400, "session_id must be a string")
    if not sid_raw or not sid_raw.strip():
        if skill_name:
            return {"skill_ignored": True}
        raise HTTPException(400, "operator, runtime, session_id, status are required")
    for k in ("agent", "parent_session_id", "v", "task", "current_step",
              "model", "ts", "input", "output", "shim_version"):
        v = e.get(k)
        if v is not None and not isinstance(v, str):
            raise HTTPException(400, f"{k} must be a string")
    recv_dt = now_utc()                            # server-authoritative time (§6)
    recv = recv_dt.isoformat()
    day = stats_day_for(recv_dt)
    ts = e.get("ts") or recv
    sid = sid_raw
    status, step = e["status"], e.get("current_step")

    # §5 read-side auth gate: drop sensitive fields unless read access is protected
    src = e if read_auth_ok else {k: v for k, v in e.items() if k not in SENSITIVE_KEYS}
    inp = _clip(src.get("input"), MAX_CONTENT)
    outp = _clip(src.get("output"), MAX_CONTENT)
    meta_json = (
        _clip(json.dumps(src.get("meta"), ensure_ascii=False), MAX_META)
        if src.get("meta") else None
    )
    profile = {k: src[k] for k in PROFILE_KEYS if src.get(k) is not None}
    sv = src.get("shim_version")
    shim_version = sv.strip() if isinstance(sv, str) and sv.strip() else None
    return {
        "skill_ignored": False,
        "operator": src["operator"],
        "runtime": src["runtime"],
        "agent": src.get("agent"),
        "session_id": sid,
        "parent_session_id": src.get("parent_session_id"),
        "v": src.get("v"),
        "status": status,
        "task": src.get("task"),
        "current_step": step,
        "model": src.get("model"),
        "ts": ts,
        "recv_dt": recv_dt,
        "recv": recv,
        "day": day,
        "inp": inp,
        "outp": outp,
        "meta_json": meta_json,
        "skill_name": skill_name,
        "skill_mode": skill_mode,
        "profile": profile,
        "shim_version": shim_version,
    }


def _ingest_one_in_tx(conn, prepared, x_tf_token, pending_overlay):
    """Execute one prepared event inside an open SQLite transaction.

    Caller holds app._lock, owns conn.commit(), and merges pending_overlay
    into _heartbeat_pending only after commit succeeds.
    """
    recv_dt = prepared["recv_dt"]
    recv = prepared["recv"]
    day = prepared["day"]
    sid = prepared["session_id"]
    status = prepared["status"]
    step = prepared["current_step"]

    state_dirty = False
    # normalize identity: operator case/space-insensitive, runtime lowercased
    op = canon_operator(conn, prepared["operator"], recv)
    rt = (prepared["runtime"] or "").strip().lower()
    ag = prepared["agent"] or rt                      # agent identity label
    verified = 1 if verify_operator(conn, op, x_tf_token) else 0

    # Usage is processed before heartbeat dedup so a repeated tool step can
    # still record the first sighting of session×skill.
    skill_name = prepared["skill_name"]
    if skill_name:
        if conn.execute("""INSERT OR IGNORE INTO skill_uses
          (session_id,skill,mode,operator,runtime,day,first_seen) VALUES(?,?,?,?,?,?,?)""",
          (sid, skill_name, prepared["skill_mode"], op, rt, day, recv)).rowcount:
            state_dirty = True
        conn.execute("INSERT OR IGNORE INTO skills_seen(name,first_day) VALUES(?,?)",
                     (skill_name, day))

    # OPTIONAL profile payload — full-snapshot replace per identity (§6)
    profile = prepared["profile"]
    if profile:
        state_dirty = True
        conn.execute("""INSERT INTO profiles(operator,ak,runtime,json,updated)
          VALUES(?,?,?,?,?)
          ON CONFLICT(operator,ak,runtime) DO UPDATE SET json=excluded.json,updated=excluded.updated""",
          (op, ag, rt, json.dumps(profile, ensure_ascii=False), recv))
        for nm in _skill_names(profile.get("skills")):
            conn.execute("INSERT OR IGNORE INTO skills_seen(name,first_day) VALUES(?,?)", (nm, day))

    # OPTIONAL shim_version — sticky per identity.
    sv = prepared["shim_version"]
    if sv:
        if conn.execute("""INSERT INTO agent_shim_versions(operator,ak,runtime,shim_version,updated)
          VALUES(?,?,?,?,?)
          ON CONFLICT(operator,ak,runtime) DO UPDATE SET
            shim_version=excluded.shim_version, updated=excluded.updated
          WHERE agent_shim_versions.shim_version IS NOT excluded.shim_version""",
          (op, ag, rt, sv, recv)).rowcount:
            state_dirty = True

    # dedup key now includes session_id (§6) so concurrent sessions of one
    # identity don't swallow each other's liveness.
    last = conn.execute("""SELECT id,status,current_step,last_seen,recv,ts FROM events
        WHERE operator=? AND runtime=? AND COALESCE(agent,runtime)=? AND session_id=?
        ORDER BY id DESC LIMIT 1""", (op, rt, ag, sid)).fetchone()
    synthetic_deadline = None
    if _is_turn_heartbeat(status, step):
        synthetic_deadline, ignored_reason = _turn_heartbeat_window(
            conn, op, rt, ag, sid, recv_dt,
        )
        if ignored_reason:
            return {
                "ok": True,
                "heartbeat": True,
                "ignored": True,
                "reason": ignored_reason,
                "verified": bool(verified),
            }, state_dirty
    same_state = (last and last["status"] == status
                  and (last["current_step"] or "") == (step or ""))
    confirmed = _last_confirmed_heartbeat(last, pending_overlay) if same_state else None
    if same_state and not _heartbeat_gap_exceeded(confirmed, recv_dt):
        eid = int(last["id"])
        if not state_dirty and _heartbeat_batch_seconds() > 0:
            _start_heartbeat_flush_thread()
            bounded = _bounded_heartbeat(recv, synthetic_deadline)
            current = _effective_pending(eid, pending_overlay)
            pending_overlay[eid] = _latest_heartbeat(current, bounded) or current or bounded
        else:
            # semantic writes stay immediate; otherwise pure liveness can batch.
            last_seen = _bounded_heartbeat(
                _latest_heartbeat(confirmed, recv) or recv,
                synthetic_deadline,
            )
            conn.execute("UPDATE events SET last_seen=? WHERE id=?", (last_seen, eid))
            state_dirty = True
            pending_overlay[eid] = None
        return {"ok": True, "heartbeat": True, "verified": bool(verified)}, state_dirty

    pending_to_drop = _persist_pending_heartbeat(conn, last, pending_overlay)
    event_source = "heartbeat_resume" if same_state else "heartbeat"
    conn.execute("""INSERT INTO events
      (ts,recv,day,last_seen,v,operator,agent,runtime,session_id,parent_session_id,verified,
       status,task,current_step,model,input,output,meta,source)
      VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
      (prepared["ts"], recv, day, recv, prepared["v"], op, prepared["agent"], rt, sid,
       prepared["parent_session_id"], verified, status,
       prepared["task"], step, prepared["model"],
       prepared["inp"], prepared["outp"], prepared["meta_json"], event_source))
    _maybe_prune(conn)
    if pending_to_drop is not None:
        pending_overlay[int(last["id"])] = None
    return {"ok": True, "logged": True, "verified": bool(verified)}, True


@router.post("/v1/events")
async def ingest_event(request: Request, x_tf_key: str = Header(default=""),
                       x_tf_token: str = Header(default="")):
    from server import app
    from server.config import MAX_BODY
    check_auth(x_tf_key)
    # §8 reject oversized bodies before parsing
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise HTTPException(413, f"body exceeds {MAX_BODY} bytes")
    try:
        e = json.loads(raw)
    except Exception:
        raise HTTPException(400, "invalid JSON body")
    prepared = _prepare_event(e, app.READ_AUTH_OK)
    if prepared["skill_ignored"]:
        return {"ok": True, "logged": False, "skill_ignored": True}

    pending_overlay = {}
    with app._lock, closing(db()) as conn:
        result, state_dirty = _ingest_one_in_tx(conn, prepared, x_tf_token, pending_overlay)
        conn.commit()
        _commit_pending_overlay(pending_overlay)
    if state_dirty:
        _mark_state_dirty()
    return result


@router.post("/v1/events/batch")
async def ingest_events_batch(request: Request, x_tf_key: str = Header(default=""),
                              x_tf_token: str = Header(default="")):
    from server import app
    from server.config import MAX_BATCH_BODY, MAX_BATCH_EVENTS
    check_auth(x_tf_key)
    raw = await request.body()
    if len(raw) > MAX_BATCH_BODY:
        raise HTTPException(413, f"body exceeds {MAX_BATCH_BODY} bytes")
    try:
        body = json.loads(raw)
    except Exception:
        raise HTTPException(400, "invalid JSON body")
    if not isinstance(body, dict) or not isinstance(body.get("events"), list):
        raise HTTPException(400, "events list is required")
    events = body["events"]
    if len(events) > MAX_BATCH_EVENTS:
        raise HTTPException(400, f"batch exceeds {MAX_BATCH_EVENTS} events")
    if not events:
        return {"ok": True, "accepted": 0, "rejected": 0, "results": []}

    pending_overlay = {}
    any_dirty = False
    accepted = 0
    rejected = 0
    results = []
    with app._lock, closing(db()) as conn:
        conn.execute("BEGIN")
        try:
            for i, raw_item in enumerate(events):
                try:
                    prepared = _prepare_event(raw_item, app.READ_AUTH_OK)
                except HTTPException as exc:
                    rejected += 1
                    results.append({
                        "index": i, "ok": False, "status": exc.status_code, "detail": exc.detail,
                    })
                    continue
                if prepared["skill_ignored"]:
                    accepted += 1
                    results.append({"index": i, "ok": True, "logged": False, "skill_ignored": True})
                    continue
                sp = f"item_{i}"
                conn.execute(f"SAVEPOINT {sp}")
                try:
                    res, dirty = _ingest_one_in_tx(conn, prepared, x_tf_token, pending_overlay)
                except HTTPException as exc:
                    conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                    conn.execute(f"RELEASE SAVEPOINT {sp}")
                    rejected += 1
                    results.append({
                        "index": i, "ok": False, "status": exc.status_code, "detail": exc.detail,
                    })
                    continue
                conn.execute(f"RELEASE SAVEPOINT {sp}")
                accepted += 1
                if dirty:
                    any_dirty = True
                results.append({"index": i, **res})
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        _commit_pending_overlay(pending_overlay)
    if any_dirty:
        _mark_state_dirty()
    return {"ok": True, "accepted": accepted, "rejected": rejected, "results": results}
