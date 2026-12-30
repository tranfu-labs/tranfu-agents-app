# Tasks: spool-batch-flush

- [x] `openspec/changes/spool-batch-flush/`：编写 proposal/design/tasks，并同步更新 `openspec/specs/ingest/spec.md` 与 `PROTOCOL.md`。
- [x] `server/config.py` & `server/routes/ingest.py`：新增 `MAX_BATCH_BODY` / `MAX_BATCH_EVENTS`，抽取 `_prepare_event` / `_ingest_one_in_tx` / `_commit_pending_overlay`，实现 `POST /v1/events/batch` 与单条复用。
- [x] `shims/tf_report.py`：实现双锁（`spool.flush.lock` + `spool.io.lock`）、有界分批、原子前缀截断、`POST /v1/events/batch` 优先及 `http.client` Keep-Alive 404/405 自动回退。
- [x] `tests/test_events_batch.py` & `tests/test_report_spool.py`：补齐服务端批量全分支测试、客户端 115+ 行与 10 并发实测、老服务端回退 Keep-Alive、毒丸容错、超时预算与并发追加不丢事件测试。
- [x] 执行 `py_compile` 与全量 `pytest --cov=server`（覆盖率 ≥ 95%）硬门禁并落盘日志。
