# Tasks: spool-batch-flush

- [x] `openspec/changes/spool-batch-flush/`：编写 proposal/design/tasks，并同步更新 `openspec/specs/ingest/spec.md` 与 `PROTOCOL.md`。
- [x] `server/config.py` & `server/routes/ingest.py` & `server/profile.py`：新增 `MAX_BATCH_BODY` / `MAX_BATCH_EVENTS`，抽取 `_prepare_event` / `_ingest_one_in_tx` / `_commit_pending_overlay`，实现显式 `BEGIN` + `SAVEPOINT` 批量事务、标量与 `profile.skills` 毒丸校验及单条复用。
- [x] `shims/tf_report.py`：实现双锁（`spool.flush.lock` + `spool.io.lock`）、`TOTAL_BUDGET = 6.0s` / `FLUSH_BUDGET = 2.5s` 总预算、原子前缀截断失败中止、`POST /v1/events/batch` 优先、`http.client` Keep-Alive（含 `SSLEOFError` 重连、代理与 `307`/`308` 回退）及 `404/405/413` 自动降级。
- [x] `tests/test_events_batch.py` & `tests/test_report_spool.py`：补齐服务端显式事务回滚、毒丸校验、全局 pending 清理，以及客户端黑洞超时、锁超时、代理/308、SSL 重连、405/413/401、SPOOL_MAX 对齐与 `_file_lock` 异常回归测试。
- [x] 执行 `py_compile` 与全量 `pytest --cov=server`（覆盖率 ≥ 95%）硬门禁并落盘日志。
