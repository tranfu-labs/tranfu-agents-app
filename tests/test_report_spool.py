"""客户端 shims/tf_report.py spool 双锁、批量补发、Keep-Alive 降级与并发压测。"""
import fcntl
import http.server
import json
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.request

import pytest

SHIMS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "shims"))
if SHIMS_DIR not in sys.path:
    sys.path.insert(0, SHIMS_DIR)

import tf_report  # noqa: E402


class _MockCollectorServer:
    """Real local HTTP/1.1 Keep-Alive server for deterministic client testing."""

    def __init__(self, *, support_batch=True, batch_status=200,
                 single_status_fn=None, delay_sec=0.0, drop_after=0,
                 path_prefix="", on_batch_hook=None, redirect_308_to=None,
                 redirect_status=308):
        self.support_batch = support_batch
        self.batch_status = batch_status
        self.single_status_fn = single_status_fn
        self.delay_sec = delay_sec
        self.drop_after = drop_after
        self.path_prefix = path_prefix.rstrip("/")
        self.on_batch_hook = on_batch_hook
        self.redirect_308_to = redirect_308_to
        self.redirect_status = redirect_status

        self.lock = threading.Lock()
        self.received_events = []
        self.received_headers = []
        self.batch_requests = 0
        self.single_requests = 0
        self.connections_opened = 0
        self._req_counter = 0

        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                pass

            def setup(self):
                super().setup()
                with parent.lock:
                    parent.connections_opened += 1

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length else b"{}"
                with parent.lock:
                    parent._req_counter += 1
                    req_no = parent._req_counter
                if parent.drop_after and req_no == parent.drop_after:
                    # Simulate abrupt server-side Keep-Alive socket drop
                    self.close_connection = True
                    return
                if parent.delay_sec > 0:
                    time.sleep(parent.delay_sec)
                if parent.redirect_308_to:
                    self.send_response(parent.redirect_status)
                    self.send_header("Location", parent.redirect_308_to + self.path)
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    return

                with parent.lock:
                    parent.received_headers.append({
                        "x-tf-key": self.headers.get("X-TF-Key", ""),
                        "x-tf-token": self.headers.get("X-TF-Token", ""),
                    })

                batch_path = parent.path_prefix + "/v1/events/batch"
                single_path = parent.path_prefix + "/v1/events"

                if self.path == batch_path:
                    if not parent.support_batch:
                        self._send(404, {"detail": "Not Found"})
                        return
                    if parent.on_batch_hook:
                        parent.on_batch_hook(req_no)
                    if parent.batch_status != 200:
                        self._send(parent.batch_status, {"detail": "batch error"})
                        return
                    data = json.loads(raw)
                    evs = data.get("events", [])
                    with parent.lock:
                        parent.batch_requests += 1
                        parent.received_events.extend(evs)
                    self._send(200, {
                        "ok": True, "accepted": len(evs), "rejected": 0, "results": [],
                    })
                    return

                if self.path == single_path:
                    ev = json.loads(raw)
                    code = parent.single_status_fn(ev) if parent.single_status_fn else 200
                    with parent.lock:
                        parent.single_requests += 1
                        if 200 <= code < 300:
                            parent.received_events.append(ev)
                    self._send(code, {"ok": 200 <= code < 300})
                    return

                self._send(404, {"detail": "Not Found"})

            def _send(self, code, obj):
                body = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                self.wfile.write(body)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}{self.path_prefix}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)


def _make_ev(idx, tag="spool"):
    return {
        "v": "0.1", "operator": "alice", "runtime": "codex",
        "session_id": f"{tag}-{idx}", "status": "running", "current_step": f"step-{idx}",
    }


def _write_spool(spool_path, items):
    with open(spool_path, "w", encoding="utf-8") as f:
        for item in items:
            if isinstance(item, str):
                f.write(item + "\n")
            else:
                f.write(json.dumps(item) + "\n")


def test_115_spool_and_10_concurrent_processes_no_storm_no_loss(tmp_path):
    """Real multi-process stress test: 115 spooled events + 10 concurrent
    tf_report.py invocations under 8s timeout."""
    spool = tmp_path / "spool.ndjson"
    _write_spool(spool, [_make_ev(i, "backlog") for i in range(115)])

    srv = _MockCollectorServer(support_batch=True)
    try:
        script = os.path.join(SHIMS_DIR, "tf_report.py")
        # Override HOME so tf_report.py resolves ~/.tranfu/spool.ndjson inside tmp_path
        tranfu_dir = tmp_path / ".tranfu"
        tranfu_dir.mkdir()
        os.replace(spool, tranfu_dir / "spool.ndjson")

        env = os.environ.copy()
        env.update({
            "HOME": str(tmp_path),
            "TF_SERVER": srv.url,
            "TF_KEY": "k",
            "TF_OPERATOR": "alice",
            "TF_RUNTIME": "codex",
        })

        t0 = time.monotonic()
        procs = [
            subprocess.Popen(
                [sys.executable, script, "--status", "running",
                 "--step", f"live-{i}", "--session", f"live-{i}"],
                env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            for i in range(10)
        ]
        for p in procs:
            assert p.wait(timeout=8) == 0
        elapsed = time.monotonic() - t0

        assert elapsed < 5.0
        # 115 backlog -> 3 batch POSTs (50 + 50 + 15); 10 live -> 10 single POSTs.
        # Non-blocking flush lock prevents the other 9 processes from replaying!
        assert srv.batch_requests <= 4
        assert srv.single_requests == 10
        assert not (tranfu_dir / "spool.ndjson").exists()

        got_sessions = {e["session_id"] for e in srv.received_events}
        expected_backlog = {f"backlog-{i}" for i in range(115)}
        expected_live = {f"live-{i}" for i in range(10)}
        assert expected_backlog.issubset(got_sessions)
        assert expected_live.issubset(got_sessions)
    finally:
        srv.close()


def test_old_server_404_fallback_uses_keep_alive_single_connection_and_prefix(
        tmp_path, monkeypatch):
    spool = tmp_path / "spool.ndjson"
    _write_spool(spool, [_make_ev(i, "old") for i in range(12)])
    monkeypatch.setattr(tf_report, "SPOOL", str(spool))
    monkeypatch.setattr(tf_report, "BATCH_SIZE", 5)

    srv = _MockCollectorServer(support_batch=False, path_prefix="/tranfu")
    try:
        tf_report._flush_spool(srv.url)
        assert not spool.exists()
        assert srv.single_requests == 12
        assert len(srv.received_events) == 12
        # 1 batch probe (404) + 12 single POSTs all reused a SINGLE Keep-Alive socket!
        assert srv.connections_opened == 1
    finally:
        srv.close()


def test_keep_alive_reconnects_after_server_drops_socket(tmp_path, monkeypatch):
    spool = tmp_path / "spool.ndjson"
    _write_spool(spool, [_make_ev(i, "drop") for i in range(5)])
    monkeypatch.setattr(tf_report, "SPOOL", str(spool))

    # Drop the 3rd request (after 404 batch probe + 1st single POST)
    srv = _MockCollectorServer(support_batch=False, drop_after=3)
    try:
        tf_report._flush_spool(srv.url)
        assert not spool.exists()
        assert len(srv.received_events) == 5
        assert srv.connections_opened == 2
    finally:
        srv.close()


def test_poison_pills_are_skipped_and_never_wedge_queue(tmp_path, monkeypatch):
    spool = tmp_path / "spool.ndjson"
    # Case 1: pure poison chunk (no network call at all)
    _write_spool(spool, ["{broken json", "[1, 2, 3]", '"just a string"'])
    monkeypatch.setattr(tf_report, "SPOOL", str(spool))
    srv = _MockCollectorServer(support_batch=True)
    try:
        tf_report._flush_spool(srv.url)
        assert not spool.exists()
        assert srv.batch_requests == 0
        assert srv.single_requests == 0

        # Case 2: fallback mode with 400/403/413 permanent errors + bad JSON + valid events
        _write_spool(spool, [
            "{bad-json",
            _make_ev(1, "bad400"),
            _make_ev(2, "good"),
            _make_ev(3, "bad403"),
            _make_ev(4, "good"),
        ])
    finally:
        srv.close()

    def status_fn(ev):
        if ev["session_id"].startswith("bad400"):
            return 400
        if ev["session_id"].startswith("bad403"):
            return 403
        return 200

    srv2 = _MockCollectorServer(support_batch=False, single_status_fn=status_fn)
    try:
        tf_report._flush_spool(srv2.url)
        assert not spool.exists()
        assert [e["session_id"] for e in srv2.received_events] == ["good-2", "good-4"]
    finally:
        srv2.close()


def test_flush_budget_stops_and_preserves_progress_without_replay(tmp_path, monkeypatch):
    spool = tmp_path / "spool.ndjson"
    _write_spool(spool, [_make_ev(i, "slow") for i in range(6)])
    monkeypatch.setattr(tf_report, "SPOOL", str(spool))
    monkeypatch.setattr(tf_report, "BATCH_SIZE", 2)
    monkeypatch.setattr(tf_report, "FLUSH_BUDGET", 0.15)

    real_consume = tf_report._consume_spool_prefix
    consume_calls = [0]

    def slow_after_first_consume(lines):
        ok = real_consume(lines)
        consume_calls[0] += 1
        if consume_calls[0] == 1:
            # Deterministically expire FLUSH_BUDGET right after batch 1 commits
            time.sleep(0.18)
        return ok

    monkeypatch.setattr(tf_report, "_consume_spool_prefix", slow_after_first_consume)

    srv = _MockCollectorServer(support_batch=True)
    try:
        assert tf_report._flush_spool(srv.url) == "budget"
        assert srv.batch_requests == 1
        sent_first = [e["session_id"] for e in srv.received_events]
        assert sent_first == ["slow-0", "slow-1"]
        assert spool.exists()
        remaining = spool.read_text(encoding="utf-8").splitlines()
        assert len(remaining) == 4

        # Next flush finishes the rest with ZERO duplicate replay
        monkeypatch.setattr(tf_report, "FLUSH_BUDGET", 2.5)
        assert tf_report._flush_spool(srv.url) == "ok"
        assert not spool.exists()
        all_sent = [e["session_id"] for e in srv.received_events]
        assert all_sent == [f"slow-{i}" for i in range(6)]
    finally:
        srv.close()


def test_concurrent_append_during_flush_network_io_is_preserved(tmp_path, monkeypatch):
    """spool.io.lock must NOT be held across network I/O, and prefix truncation
    must preserve lines appended while the HTTP request was in flight."""
    spool = tmp_path / "spool.ndjson"
    _write_spool(spool, [_make_ev(i, "init") for i in range(3)])
    monkeypatch.setattr(tf_report, "SPOOL", str(spool))
    monkeypatch.setattr(tf_report, "BATCH_SIZE", 3)

    appended_ev = _make_ev(99, "concurrent")

    def on_batch(req_no):
        if req_no == 1:
            # Concurrently append while batch 1 is in flight!
            tf_report._spool_append(appended_ev)

    srv = _MockCollectorServer(support_batch=True, on_batch_hook=on_batch)
    try:
        tf_report._flush_spool(srv.url)
        assert not spool.exists()
        got = [e["session_id"] for e in srv.received_events]
        assert got == ["init-0", "init-1", "init-2", "concurrent-99"]
    finally:
        srv.close()


def test_transient_500_stops_flush_and_keeps_spool(tmp_path, monkeypatch):
    spool = tmp_path / "spool.ndjson"
    _write_spool(spool, [_make_ev(i, "err") for i in range(4)])
    monkeypatch.setattr(tf_report, "SPOOL", str(spool))

    srv = _MockCollectorServer(support_batch=True, batch_status=503)
    try:
        tf_report._flush_spool(srv.url)
        assert spool.exists()
        assert len(spool.read_text(encoding="utf-8").splitlines()) == 4
    finally:
        srv.close()


def test_spool_append_truncates_to_spool_max_atomically(tmp_path, monkeypatch):
    spool = tmp_path / "spool.ndjson"
    monkeypatch.setattr(tf_report, "SPOOL", str(spool))
    monkeypatch.setattr(tf_report, "SPOOL_MAX", 5)

    for i in range(8):
        tf_report._spool_append(_make_ev(i, "cap"))

    lines = [json.loads(ln)["session_id"] for ln in spool.read_text(encoding="utf-8").splitlines()]
    assert lines == ["cap-3", "cap-4", "cap-5", "cap-6", "cap-7"]


def test_no_spool_flag_never_flushes_or_appends(tmp_path, monkeypatch):
    spool = tmp_path / "spool.ndjson"
    _write_spool(spool, [_make_ev(0, "keep")])
    monkeypatch.setattr(tf_report, "SPOOL", str(spool))
    monkeypatch.setattr(tf_report, "_post", lambda server, payload: False)
    monkeypatch.setenv("TF_SERVER", "http://127.0.0.1:1")
    monkeypatch.setenv("TF_OPERATOR", "alice")
    monkeypatch.setenv("TF_RUNTIME", "codex")
    monkeypatch.setattr(sys, "argv", [
        "tf_report.py", "--status", "running", "--step", "turn heartbeat",
        "--session", "hb-1", "--no-spool",
    ])
    tf_report.main()
    lines = spool.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["session_id"] == "keep-0"


def test_blackhole_server_finishes_under_8s_and_spools_current_event(tmp_path, monkeypatch):
    """Under a blackhole TCP server that accepts connections and never replies,
    main() must finish well below the 8s hook kill timeout and persist the
    current event to spool."""
    srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv_sock.bind(("127.0.0.1", 0))
    srv_sock.listen(5)
    port = srv_sock.getsockname()[1]
    accepted = []
    stop_ev = threading.Event()

    def _accept_loop():
        srv_sock.settimeout(0.1)
        while not stop_ev.is_set():
            try:
                c, _ = srv_sock.accept()
                accepted.append(c)
            except socket.timeout:
                continue
            except OSError:
                break

    t = threading.Thread(target=_accept_loop, daemon=True)
    t.start()

    try:
        spool = tmp_path / "spool.ndjson"
        _write_spool(spool, [_make_ev(0, "old-backlog")])
        monkeypatch.setattr(tf_report, "SPOOL", str(spool))
        monkeypatch.setattr(tf_report, "FLUSH_BUDGET", 0.4)
        monkeypatch.setattr(tf_report, "BATCH_TIMEOUT", 0.4)
        monkeypatch.setattr(tf_report, "TOTAL_BUDGET", 1.2)
        monkeypatch.setattr(tf_report, "TIMEOUT", 5)
        monkeypatch.setenv("TF_SERVER", f"http://127.0.0.1:{port}")
        monkeypatch.setenv("TF_OPERATOR", "alice")
        monkeypatch.setenv("TF_RUNTIME", "codex")
        monkeypatch.setattr(sys, "argv", [
            "tf_report.py", "--status", "done", "--step", "finished", "--session", "live-bh",
        ])

        t0 = time.monotonic()
        tf_report.main()
        elapsed = time.monotonic() - t0

        # Flush aborted as unreachable in ~0.4s -> main() skipped _post (which had TIMEOUT=5)!
        assert elapsed < 2.0
        sessions = [
            json.loads(ln)["session_id"] for ln in spool.read_text(encoding="utf-8").splitlines()
        ]
        assert sessions == ["old-backlog-0", "live-bh"]
    finally:
        stop_ev.set()
        srv_sock.close()
        for c in accepted:
            try:
                c.close()
            except Exception:
                pass
        t.join(timeout=1)


def test_consume_spool_prefix_lock_timeout_returns_false_and_stops_replay(tmp_path, monkeypatch):
    spool = tmp_path / "spool.ndjson"
    _write_spool(spool, [_make_ev(i, "lk") for i in range(4)])
    monkeypatch.setattr(tf_report, "SPOOL", str(spool))
    monkeypatch.setattr(tf_report, "BATCH_SIZE", 2)
    monkeypatch.setattr(tf_report, "IO_LOCK_TIMEOUT", 0.05)

    lock_file = tmp_path / "spool.io.lock"
    holder = {"fh": None}

    def on_batch(req_no):
        if req_no == 1:
            # Acquire spool.io.lock while batch 1 is in flight so _consume_spool_prefix times out
            fh = open(lock_file, "a+")
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            holder["fh"] = fh

    srv = _MockCollectorServer(support_batch=True, on_batch_hook=on_batch)
    try:
        status = tf_report._flush_spool(srv.url)
        assert status == "io_locked"
        # Must stop after batch 1 instead of looping and replaying batch 1!
        assert srv.batch_requests == 1
        # Direct call while lock is held also returns False
        assert tf_report._consume_spool_prefix(["dummy"]) is False
    finally:
        if holder["fh"] is not None:
            fcntl.flock(holder["fh"].fileno(), fcntl.LOCK_UN)
            holder["fh"].close()
        srv.close()


def test_keep_alive_poster_proxy_and_308_redirect_fallback(tmp_path, monkeypatch):
    # Part A: proxy detected -> falls back to urllib.request.urlopen
    calls = []

    class _DummyResp:
        status = 200

        def read(self):
            return b"{}"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"http": "http://proxy.local:8080"})
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda host: False)
    monkeypatch.setattr(
        tf_report, "_urlopen",
        lambda req, timeout=None: (calls.append((req.full_url, timeout)), _DummyResp())[1],
    )
    poster = tf_report._KeepAlivePoster("http://collector.example.com:8788")
    code = poster.post_json("/v1/events/batch", {"events": []}, 2.0, deadline=time.monotonic() + 2.0)
    assert code == 200
    assert len(calls) == 1
    assert calls[0][0] == "http://collector.example.com:8788/v1/events/batch"

    # Part B: same-host 307 & 308 redirects preserve X-TF-Key / X-TF-Token
    monkeypatch.undo()
    monkeypatch.setenv("TF_KEY", "secret-team-key")
    monkeypatch.setenv("TF_TOKEN", "ttk_operator_token")
    for status_code in (307, 308):
        spool = tmp_path / f"spool-{status_code}.ndjson"
        _write_spool(spool, [_make_ev(i, f"redir{status_code}") for i in range(2)])
        monkeypatch.setattr(tf_report, "SPOOL", str(spool))

        target_srv = _MockCollectorServer(support_batch=True)
        redir_srv = _MockCollectorServer(
            support_batch=True, redirect_308_to=target_srv.url, redirect_status=status_code,
        )
        try:
            tf_report._flush_spool(redir_srv.url)
            assert not spool.exists()
            assert [e["session_id"] for e in target_srv.received_events] == [
                f"redir{status_code}-0", f"redir{status_code}-1",
            ]
            assert target_srv.received_headers[0]["x-tf-key"] == "secret-team-key"
            assert target_srv.received_headers[0]["x-tf-token"] == "ttk_operator_token"
        finally:
            redir_srv.close()
            target_srv.close()


def test_redirect_blocks_cross_host_and_https_downgrade(tmp_path, monkeypatch):
    assert tf_report._is_safe_redirect("https://a.example/v1/events", "https://a.example:8443/v1/events")
    assert not tf_report._is_safe_redirect("https://a.example/v1/events", "http://a.example/v1/events")
    assert not tf_report._is_safe_redirect("https://a.example/v1/events", "https://evil.example/v1/events")
    assert not tf_report._is_safe_redirect("http://127.0.0.1:8000/v1/events", "http://localhost:8001/v1/events")
    assert not tf_report._is_safe_redirect("http://127.0.0.1:8000/v1/events", "file:///etc/passwd")

    # Cross-host 307/308 redirect from 127.0.0.1 -> localhost must NOT leak credentials
    monkeypatch.setenv("TF_KEY", "secret-team-key")
    monkeypatch.setenv("TF_TOKEN", "ttk_secret")
    target_srv = _MockCollectorServer(support_batch=True)
    cross_host_target = target_srv.url.replace("127.0.0.1", "localhost")
    redir_srv = _MockCollectorServer(
        support_batch=True, redirect_308_to=cross_host_target, redirect_status=308,
    )
    try:
        # 1) _KeepAlivePoster rejects cross-host 308 and returns 308 without calling target
        poster = tf_report._KeepAlivePoster(redir_srv.url)
        code = poster.post_json("/v1/events/batch", {"events": [_make_ev(1)]}, 2.0)
        poster.close()
        assert code == 308
        assert target_srv.received_events == []
        assert target_srv.received_headers == []

        # 2) _post (via _SafeRedirectHandler) also rejects cross-host 308
        assert tf_report._post(redir_srv.url, _make_ev(2), timeout=2.0) is False
        assert target_srv.received_events == []
        assert target_srv.received_headers == []
    finally:
        redir_srv.close()
        target_srv.close()


def test_malformed_server_url_never_raises_and_exhausted_budget_spools(tmp_path, monkeypatch):
    assert tf_report._post("127.0.0.1:8788", _make_ev(1), timeout=1.0) is False
    assert tf_report._post("http://127.0.0.1:badport", _make_ev(1), timeout=1.0) is False

    for bad_url in ("127.0.0.1:8788", "http://127.0.0.1:badport", "ftp://127.0.0.1:21"):
        poster = tf_report._KeepAlivePoster(bad_url)
        assert poster.post_json("/v1/events/batch", {"events": []}, 1.0) is None
        poster.close()

    # Exhausted TOTAL_BUDGET skips _post and spools directly
    spool = tmp_path / "spool.ndjson"
    monkeypatch.setattr(tf_report, "SPOOL", str(spool))
    monkeypatch.setattr(tf_report, "TOTAL_BUDGET", 0.0)
    monkeypatch.setenv("TF_SERVER", "http://127.0.0.1:9")
    monkeypatch.setenv("TF_OPERATOR", "alice")
    monkeypatch.setenv("TF_RUNTIME", "codex")
    post_called = []
    monkeypatch.setattr(tf_report, "_post", lambda *a, **kw: (post_called.append(True), True)[1])
    monkeypatch.setattr(sys, "argv", ["tf_report.py", "--status", "done", "--session", "s-budget"])
    tf_report.main()
    assert post_called == []
    assert spool.exists()
    assert len(spool.read_text(encoding="utf-8").splitlines()) == 1


def test_keep_alive_poster_reconnects_on_ssl_eof_error(monkeypatch):
    class _BrokenSSLConn:
        timeout = 2.0
        sock = None

        def request(self, *a, **kw):
            raise ssl.SSLEOFError("EOF occurred in violation of protocol")

        def close(self):
            pass

    class _GoodResp:
        status = 200
        will_close = False

        def read(self):
            return b'{"ok":true}'

    class _GoodConn:
        timeout = 2.0
        sock = None

        def request(self, *a, **kw):
            pass

        def getresponse(self):
            return _GoodResp()

        def close(self):
            pass

    connect_calls = []
    poster = tf_report._KeepAlivePoster("https://collector.example.com")
    poster._conn = _BrokenSSLConn()
    monkeypatch.setattr(poster, "_needs_proxy", lambda: False)
    monkeypatch.setattr(
        poster, "_connect",
        lambda timeout: (connect_calls.append(timeout), _GoodConn())[1],
    )
    status = poster.post_json("/v1/events/batch", {"events": []}, 2.0, deadline=time.monotonic() + 2.0)
    assert status == 200
    assert len(connect_calls) == 1
    poster.close()


def test_old_server_405_fallback_uses_keep_alive(tmp_path, monkeypatch):
    spool = tmp_path / "spool.ndjson"
    _write_spool(spool, [_make_ev(i, "m405") for i in range(4)])
    monkeypatch.setattr(tf_report, "SPOOL", str(spool))

    srv = _MockCollectorServer(support_batch=True, batch_status=405)
    try:
        tf_report._flush_spool(srv.url)
        assert not spool.exists()
        assert srv.single_requests == 4
        assert srv.connections_opened == 1
        assert [e["session_id"] for e in srv.received_events] == [f"m405-{i}" for i in range(4)]
    finally:
        srv.close()


def test_batch_413_falls_back_to_single_and_skips_oversized_single_413(tmp_path, monkeypatch):
    spool = tmp_path / "spool.ndjson"
    _write_spool(spool, [
        _make_ev(0, "ok"),
        _make_ev(1, "huge413"),
        _make_ev(2, "ok"),
    ])
    monkeypatch.setattr(tf_report, "SPOOL", str(spool))

    def single_fn(ev):
        return 413 if ev["session_id"].startswith("huge413") else 200

    srv = _MockCollectorServer(support_batch=True, batch_status=413, single_status_fn=single_fn)
    try:
        tf_report._flush_spool(srv.url)
        assert not spool.exists()
        assert [e["session_id"] for e in srv.received_events] == ["ok-0", "ok-2"]
    finally:
        srv.close()


def test_401_auth_failure_aborts_and_preserves_spool_in_batch_and_single(tmp_path, monkeypatch):
    # Case 1: batch 401
    spool = tmp_path / "spool.ndjson"
    _write_spool(spool, [_make_ev(i, "auth") for i in range(3)])
    monkeypatch.setattr(tf_report, "SPOOL", str(spool))

    srv1 = _MockCollectorServer(support_batch=True, batch_status=401)
    try:
        assert tf_report._flush_spool(srv1.url) == "unreachable"
        assert len(spool.read_text(encoding="utf-8").splitlines()) == 3
    finally:
        srv1.close()

    # Case 2: single fallback 401
    srv2 = _MockCollectorServer(support_batch=False, single_status_fn=lambda ev: 401)
    try:
        assert tf_report._flush_spool(srv2.url) == "unreachable"
        assert len(spool.read_text(encoding="utf-8").splitlines()) == 3
    finally:
        srv2.close()


def test_concurrent_append_triggering_spool_max_trim_aligns_prefix_offset(tmp_path, monkeypatch):
    spool = tmp_path / "spool.ndjson"
    _write_spool(spool, [_make_ev(i, "trim") for i in range(4)])
    monkeypatch.setattr(tf_report, "SPOOL", str(spool))
    monkeypatch.setattr(tf_report, "SPOOL_MAX", 4)
    monkeypatch.setattr(tf_report, "BATCH_SIZE", 3)

    def on_batch(req_no):
        if req_no == 1:
            # While batch [trim-0, trim-1, trim-2] is in flight, append trim-4 and trim-5.
            # SPOOL_MAX=4 trims spool to [trim-2, trim-3, trim-4, trim-5].
            tf_report._spool_append(_make_ev(4, "trim"))
            tf_report._spool_append(_make_ev(5, "trim"))

    srv = _MockCollectorServer(support_batch=True, on_batch_hook=on_batch)
    try:
        tf_report._flush_spool(srv.url)
        assert not spool.exists()
        # trim-2 must be dropped by offset alignment (not replayed!), and trim-3/4/5 all delivered.
        assert [e["session_id"] for e in srv.received_events] == [
            "trim-0", "trim-1", "trim-2", "trim-3", "trim-4", "trim-5",
        ]
    finally:
        srv.close()


def test_file_lock_unacquired_body_exception_does_not_double_yield(tmp_path):
    lock_file = tmp_path / "contention.lock"
    fh = open(lock_file, "a+")
    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        with pytest.raises(ValueError, match="caller boom"):
            with tf_report._file_lock(str(lock_file), blocking=False) as acquired:
                assert acquired is False
                raise ValueError("caller boom")
    finally:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        fh.close()
