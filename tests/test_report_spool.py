"""客户端 shims/tf_report.py spool 双锁、批量补发、Keep-Alive 降级与并发压测。"""
import http.server
import json
import os
import subprocess
import sys
import threading
import time

import pytest

SHIMS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "shims"))
if SHIMS_DIR not in sys.path:
    sys.path.insert(0, SHIMS_DIR)

import tf_report  # noqa: E402


class _MockCollectorServer:
    """Real local HTTP/1.1 Keep-Alive server for deterministic client testing."""

    def __init__(self, *, support_batch=True, batch_status=200,
                 single_status_fn=None, delay_sec=0.0, drop_after=0,
                 path_prefix="", on_batch_hook=None):
        self.support_batch = support_batch
        self.batch_status = batch_status
        self.single_status_fn = single_status_fn
        self.delay_sec = delay_sec
        self.drop_after = drop_after
        self.path_prefix = path_prefix.rstrip("/")
        self.on_batch_hook = on_batch_hook

        self.lock = threading.Lock()
        self.received_events = []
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

    srv = _MockCollectorServer(support_batch=True, delay_sec=0.12)
    try:
        tf_report._flush_spool(srv.url)
        # Should have sent 1-2 batches (not all 3), and truncated what was sent
        assert 1 <= srv.batch_requests <= 2
        sent_first = [e["session_id"] for e in srv.received_events]
        assert spool.exists()
        remaining = spool.read_text(encoding="utf-8").splitlines()
        assert len(remaining) == 6 - len(sent_first)

        # Next flush finishes the rest with ZERO duplicate replay
        monkeypatch.setattr(tf_report, "FLUSH_BUDGET", 3.5)
        tf_report._flush_spool(srv.url)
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
