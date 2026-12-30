#!/usr/bin/env python3
"""
TRANFU//AGENTS — unified event emitter (stdlib only). Implements TATP v0.1.

Posts one heartbeat/event. With --profile it also auto-detects and attaches
the optional profile fields (via tf_profile.py). Used by tf_client.sh / tf-run
(on the 'started' event) and can be called directly by hooks.

  python3 tf_report.py --status running --task "改写文案" --step "drafting hero"
  python3 tf_report.py --status started --task "重构支付" --profile
  python3 tf_report.py --status running --step ... --print     # dry-run, no POST
  python3 tf_report.py enroll --operator alice                 # get a per-operator token

Transport (§3): fire-and-forget with a short timeout; on failure the event is
spooled locally (~/.tranfu/spool.ndjson) and retried — best effort, at-least-once
— before the next event. Telemetry must NEVER block or break the host agent.

Env: TF_SERVER (required to POST), TF_KEY (team write key), TF_TOKEN (per-operator
     token), TF_OPERATOR, TF_RUNTIME, TF_AGENT, TF_SESSION, TF_PARENT_SESSION,
     TF_REPORT_SKILLS=0 to suppress event-level skill usage metadata
"""
import argparse
import contextlib
import http.client
import json
import os
import sys
import tempfile
import time
import urllib.parse
import urllib.request

try:
    import fcntl
except ImportError:  # pragma: no cover — non-POSIX fallback
    fcntl = None

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

PROTOCOL_VERSION = "0.1"
TIMEOUT = 5                                    # §3 short timeout
BATCH_TIMEOUT = 3.0                            # single batch POST timeout cap
SPOOL = os.path.join(os.path.expanduser("~/.tranfu"), "spool.ndjson")
SPOOL_MAX = 1000                               # §3 bounded spool (lines)
BATCH_SIZE = 50                                # max events per batch POST
BATCH_MAX_BYTES = 900 * 1024                   # stay safely below server 1 MiB limit
FLUSH_BUDGET = 3.5                             # total flush time budget (< 8s hook timeout)
IO_LOCK_TIMEOUT = 0.5                          # short lock timeout for spool file I/O
_PERMANENT_ITEM_ERRORS = (400, 403, 413)
_RECONNECT_ERRORS = (
    http.client.RemoteDisconnected,
    http.client.BadStatusLine,
    http.client.CannotSendRequest,
    BrokenPipeError,
    ConnectionResetError,
)


def _headers():
    h = {"content-type": "application/json", "X-TF-Key": os.environ.get("TF_KEY", "")}
    tok = os.environ.get("TF_TOKEN", "")
    if tok:
        h["X-TF-Token"] = tok
    return h


def _post(server, payload):
    """One best-effort POST. Returns True on success, False otherwise."""
    req = urllib.request.Request(server + "/v1/events", data=json.dumps(payload).encode(),
                                 headers=_headers(), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT):
            return True
    except Exception:
        return False


def _lock_path(name):
    spool_dir = os.path.dirname(SPOOL) or "."
    return os.path.join(spool_dir, name)


@contextlib.contextmanager
def _file_lock(path, blocking=False, timeout=0.0):
    """POSIX flock wrapper. Silently degrades to no-op on non-POSIX platforms.

    Lock files are intentionally never unlinked so concurrent processes always
    contend on the same inode.
    """
    if fcntl is None:  # pragma: no cover — non-POSIX fallback
        yield True
        return
    fh = None
    acquired = False
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        fh = open(path, "a+")
        deadline = time.monotonic() + max(0.0, timeout) if blocking else 0.0
        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                if not blocking or time.monotonic() >= deadline:
                    break
                time.sleep(0.005)
            except OSError:
                break
        yield acquired
    except Exception:
        if not acquired:
            yield False
    finally:
        if fh is not None:
            if acquired:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except Exception:
                    pass
            try:
                fh.close()
            except Exception:
                pass


def _atomic_write_lines(path, lines):
    """Atomically replace spool file with remaining lines, or unlink when empty.
    Caller must hold spool.io.lock."""
    if not lines:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        return
    spool_dir = os.path.dirname(path) or "."
    os.makedirs(spool_dir, exist_ok=True)
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix=".spool.", suffix=".tmp", dir=spool_dir)
        with os.fdopen(fd, "w", encoding="utf-8") as tf:
            tf.write("\n".join(lines) + "\n")
            tf.flush()
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _read_spool_lines():
    if not os.path.exists(SPOOL):
        return []
    with open(SPOOL, encoding="utf-8", errors="replace") as f:
        return [ln for ln in f.read().splitlines() if ln.strip()]


def _spool_append(payload):
    try:
        line = json.dumps(payload, ensure_ascii=False)
        with _file_lock(_lock_path("spool.io.lock"), blocking=True, timeout=IO_LOCK_TIMEOUT) as ok:
            if not ok:
                return
            os.makedirs(os.path.dirname(SPOOL) or ".", exist_ok=True)
            with open(SPOOL, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            lines = _read_spool_lines()
            if len(lines) > SPOOL_MAX:
                _atomic_write_lines(SPOOL, lines[-SPOOL_MAX:])
    except Exception:
        pass


def _consume_spool_prefix(consumed_raw_lines):
    """Remove the consumed prefix lines from SPOOL under spool.io.lock while
    preserving any lines concurrently appended during network I/O."""
    if not consumed_raw_lines:
        return
    try:
        with _file_lock(_lock_path("spool.io.lock"), blocking=True, timeout=IO_LOCK_TIMEOUT) as ok:
            if not ok:
                return
            cur_lines = _read_spool_lines()
            if not cur_lines:
                try:
                    os.unlink(SPOOL)
                except FileNotFoundError:
                    pass
                return
            n = len(consumed_raw_lines)
            drop = 0
            if cur_lines[:n] == consumed_raw_lines:
                drop = n
            else:
                # Handle concurrent SPOOL_MAX trim that may have dropped the oldest lines.
                for offset in range(1, n):
                    tail = consumed_raw_lines[offset:]
                    if cur_lines[:len(tail)] == tail:
                        drop = len(tail)
                        break
            if drop > 0:
                _atomic_write_lines(SPOOL, cur_lines[drop:])
    except Exception:
        pass


def _select_batch(lines):
    """Pick up to BATCH_SIZE lines whose combined encoded size stays within BATCH_MAX_BYTES."""
    chunk = []
    total_bytes = 32  # {"events":[]} framing overhead
    for ln in lines[:BATCH_SIZE]:
        ln_bytes = len(ln.encode("utf-8")) + 2
        if chunk and total_bytes + ln_bytes > BATCH_MAX_BYTES:
            break
        chunk.append(ln)
        total_bytes += ln_bytes
    return chunk


class _KeepAlivePoster:
    """Stdlib HTTP/HTTPS Keep-Alive client supporting custom ports and path prefixes."""

    def __init__(self, server):
        parsed = urllib.parse.urlsplit(server)
        self.scheme = (parsed.scheme or "http").lower()
        self.host = parsed.hostname or ""
        self.port = parsed.port
        self.base_path = parsed.path.rstrip("/")
        self._conn = None

    def _connect(self, timeout):
        if self.scheme == "https":
            return http.client.HTTPSConnection(self.host, self.port, timeout=timeout)
        return http.client.HTTPConnection(self.host, self.port, timeout=timeout)

    def close(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def post_json(self, endpoint, payload, timeout):
        if not self.host:
            return None
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        hdrs = _headers()
        hdrs["Connection"] = "keep-alive"
        path = self.base_path + endpoint
        for attempt in range(2):
            reused = self._conn is not None
            try:
                if self._conn is None:
                    self._conn = self._connect(timeout)
                else:
                    self._conn.timeout = timeout
                    if self._conn.sock is not None:
                        self._conn.sock.settimeout(timeout)
                self._conn.request("POST", path, body=body, headers=hdrs)
                resp = self._conn.getresponse()
                resp.read()
                status = resp.status
                if resp.will_close:
                    self.close()
                return status
            except _RECONNECT_ERRORS:
                self.close()
                if reused and attempt == 0:
                    continue
                return None
            except Exception:
                self.close()
                return None
        return None


def _flush_chunk_batch(poster, chunk, deadline):
    """Try sending valid dict events in chunk via POST /v1/events/batch.

    Returns (consumed_count, should_stop, keep_batch_mode).
    """
    valid = []
    for ln in chunk:
        try:
            ev = json.loads(ln)
        except Exception:
            continue
        if isinstance(ev, dict):
            valid.append(ev)
    if not valid:
        # Pure poison-pill chunk: consume immediately without hitting network.
        return len(chunk), False, True
    rem = deadline - time.monotonic()
    if rem <= 0:
        return 0, True, True
    status = poster.post_json(
        "/v1/events/batch",
        {"events": valid},
        timeout=min(BATCH_TIMEOUT, max(0.2, rem)),
    )
    if status == 200:
        # 200 means every item was either accepted or permanently rejected (400/403).
        return len(chunk), False, True
    if status in (404, 405, 413):
        # Old server without batch endpoint (404/405) or oversized batch (413):
        # fall back to Keep-Alive single-event POST.
        return 0, False, False
    return 0, True, True


def _flush_chunk_single(poster, chunk, deadline):
    """Fallback: send chunk one by one over a reused Keep-Alive connection.

    Returns (consumed_count, should_stop).
    """
    consumed = 0
    for ln in chunk:
        rem = deadline - time.monotonic()
        if rem <= 0:
            return consumed, True
        try:
            ev = json.loads(ln)
        except Exception:
            consumed += 1
            continue
        if not isinstance(ev, dict):
            consumed += 1
            continue
        status = poster.post_json(
            "/v1/events",
            ev,
            timeout=min(TIMEOUT, max(0.2, rem)),
        )
        if status is not None and (200 <= status < 300 or status in _PERMANENT_ITEM_ERRORS):
            consumed += 1
        else:
            return consumed, True
    return consumed, False


def _flush_spool(server):
    """At-least-once bounded spool flush with non-blocking flusher lock,
    batch-first delivery, Keep-Alive fallback, and atomic prefix truncation."""
    if not os.path.exists(SPOOL):
        return
    try:
        with _file_lock(_lock_path("spool.flush.lock"), blocking=False) as flush_ok:
            if not flush_ok:
                return
            deadline = time.monotonic() + FLUSH_BUDGET
            use_batch = True
            poster = _KeepAlivePoster(server)
            try:
                while time.monotonic() < deadline:
                    chunk = []
                    with _file_lock(
                        _lock_path("spool.io.lock"), blocking=True, timeout=IO_LOCK_TIMEOUT,
                    ) as io_ok:
                        if not io_ok:
                            break
                        lines = _read_spool_lines()
                        if not lines:
                            try:
                                os.unlink(SPOOL)
                            except FileNotFoundError:
                                pass
                            break
                        chunk = _select_batch(lines)
                    if not chunk:
                        break
                    if use_batch:
                        consumed, should_stop, still_batch = _flush_chunk_batch(
                            poster, chunk, deadline,
                        )
                        if not still_batch:
                            use_batch = False
                            consumed, should_stop = _flush_chunk_single(
                                poster, chunk, deadline,
                            )
                    else:
                        consumed, should_stop = _flush_chunk_single(
                            poster, chunk, deadline,
                        )
                    if consumed > 0:
                        _consume_spool_prefix(chunk[:consumed])
                    if should_stop:
                        break
            finally:
                poster.close()
    except Exception:
        pass


def _enroll(server, operator):
    req = urllib.request.Request(server + "/v1/enroll",
                                 data=json.dumps({"operator": operator}).encode(),
                                 headers=_headers(), method="POST")
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        print(r.read().decode())


def main():
    server = os.environ.get("TF_SERVER", "").rstrip("/")
    # subcommand: enroll
    if len(sys.argv) > 1 and sys.argv[1] == "enroll":
        op = sys.argv[3] if len(sys.argv) > 3 and sys.argv[2] == "--operator" else \
            (os.environ.get("TF_OPERATOR") or os.environ.get("USER") or "")
        if not server or not op:
            sys.exit("enroll: need TF_SERVER and --operator <name>")
        _enroll(server, op)
        return

    ap = argparse.ArgumentParser()
    ap.add_argument("--status", required=True)
    ap.add_argument("--task", default="")
    ap.add_argument("--step", default="")
    ap.add_argument("--agent", default="")
    ap.add_argument("--model", default="")
    ap.add_argument("--input", dest="inp", default="")
    ap.add_argument("--output", dest="outp", default="")
    ap.add_argument("--session", default="")
    ap.add_argument("--parent", default="")
    ap.add_argument("--skill", default="")
    ap.add_argument("--skill-mode", choices=("used", "equipped"), default="used")
    ap.add_argument("--profile", action="store_true", help="attach auto-detected profile")
    ap.add_argument("--shim-version", dest="shim_version", default="",
                    help="attach shim_version without the full profile collect()")
    ap.add_argument("--no-spool", action="store_true",
                    help="drop this event on transport failure; reserved for periodic heartbeats")
    ap.add_argument("--print", dest="dry", action="store_true", help="print payload, don't POST")
    a = ap.parse_args()

    op = os.environ.get("TF_OPERATOR") or os.environ.get("USER") or "unknown"
    rt = os.environ.get("TF_RUNTIME", "cli")
    agent = a.agent or os.environ.get("TF_AGENT") or ""
    sess = a.session or os.environ.get("TF_SESSION") or f"{rt}-{os.getpid()}"
    parent = a.parent or os.environ.get("TF_PARENT_SESSION") or ""

    payload = {"v": PROTOCOL_VERSION, "operator": op, "runtime": rt,
               "session_id": sess, "status": a.status}
    if agent:
        payload["agent"] = agent
    if parent:
        payload["parent_session_id"] = parent
    if a.task:
        payload["task"] = a.task
    if a.step:
        payload["current_step"] = a.step
    if a.model:
        payload["model"] = a.model
    if a.inp:
        payload["input"] = a.inp
    if a.outp:
        payload["output"] = a.outp
    if a.skill.strip() and os.environ.get("TF_REPORT_SKILLS") != "0":
        payload["skill"] = a.skill.strip()
        if a.skill_mode != "used":
            payload["skill_mode"] = a.skill_mode

    if a.profile:
        try:
            import tf_profile
            payload.update(tf_profile.collect(runtime=rt))
        except Exception:
            pass  # detection must never break reporting

    # shim_version on every event (cheap; server keeps it sticky per identity).
    # --profile already brings it in via collect(), so respect that first;
    # otherwise honor an explicit --shim-version, falling back to a cached
    # read of manifest.json so hot-path hooks pay basically nothing.
    if not payload.get("shim_version"):
        sv = (a.shim_version or "").strip()
        if not sv:
            try:
                import tf_profile
                sv = tf_profile.quick_shim_version() or ""
            except Exception:
                sv = ""
        if sv:
            payload["shim_version"] = sv

    if a.dry or not server:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    # Periodic turn heartbeats are deliberately lossy: a later heartbeat
    # supersedes a failed one and they must never evict done/error/skill rows
    # from the bounded shared spool. Normal events retain at-least-once.
    if a.no_spool:
        _post(server, payload)
        return

    # §3: flush any backlog first, then send; on failure spool (at-least-once).
    _flush_spool(server)
    if not _post(server, payload):
        _spool_append(payload)


if __name__ == "__main__":
    main()
