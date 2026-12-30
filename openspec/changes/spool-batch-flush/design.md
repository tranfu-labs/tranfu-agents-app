# Design: spool-batch-flush

## 1. 服务端 `POST /v1/events/batch` (`server/config.py`, `server/routes/ingest.py`)

### 尺寸与请求级校验（加锁前）
- 新增常量：`MAX_BATCH_BODY = 1024 * 1024`（1 MiB）、`MAX_BATCH_EVENTS = 100`。
- 锁前依次校验：
  1. `check_auth(x_tf_key)`（失败 `401`）；
  2. `len(raw) > MAX_BATCH_BODY`（`413`）；
  3. JSON 解析失败、顶层非 object 或 `events` 非 list（`400`）；
  4. `len(events) > MAX_BATCH_EVENTS`（`400`）；
  5. `events == []` 直接返回 `200 {"ok": True, "accepted": 0, "rejected": 0, "results": []}`。

### 共用核心与事务隔离
- 抽取 `_prepare_event(e, read_auth_ok)`：统一校验单条事件必须为 JSON object（同步修复单条 `/v1/events` 收到非 object JSON 时返回 400 而非 500）、必填字段、敏感字段脱敏、内容截断与 profile/`shim_version` 提取。
- 抽取 `_ingest_one_in_tx(conn, prepared, x_tf_token, pending_overlay)`：封装单条事件的身份归一化、token 校验、`skill_uses`/profile/`agent_shim_versions` 写入、synthetic heartbeat 守门、`same_state` 180s 去重 / `heartbeat_resume` 与 pending 固化。`POST /v1/events` 与 `POST /v1/events/batch` 100% 复用该函数。
- 批量在单次 `app._lock` + 单 SQLite 连接事务内循环执行：
  - 每条包裹 `SAVEPOINT item_i`；条目级 `400/403` 仅回滚该条并记录 `{"index": i, "ok": False, "status": 400|403, "detail": ...}`，其余条目继续处理，整批返回 `200` 防止队头阻塞。
  - 批内维护 `pending_overlay: dict[int, Optional[str]]`，使批内同 session 的 `same_state`、`heartbeat_resume`、即时语义写与 pending 固化逻辑与逐条上报完全等价。
  - 整批 `conn.commit()` 成功后，在 `_heartbeat_pending_lock` 内统一合并/删除 `pending_overlay`（严格遵守 `app._lock -> _heartbeat_pending_lock` 锁序）；释放锁后若 `any_dirty` 则调用一次 `_mark_state_dirty()`。

## 2. 客户端 `shims/tf_report.py`（纯标准库、静默不抛错）

### 双锁并发控制（POSIX `fcntl.flock`，非 POSIX 静默降级）
- `spool.flush.lock`（非阻塞 `LOCK_EX | LOCK_NB`）：同一时刻最多 1 个进程执行 `_flush_spool`，其余并发 Hook 进程立即跳过 flush，直接发送自身当前事件。锁文件永不删除，避免 inode 替换破坏互斥。
- `spool.io.lock`（短超时 `0.5s` 排他锁，仅包裹毫秒级文件读/截断/追加，绝不跨网络持有）：保护 `_spool_append` 与 flush 写回的原子性，确保网络发送期间并发进程追加的新行不会被覆盖。

### 有界分批 + 批量优先 + Keep-Alive 降级
- 常量：`BATCH_SIZE = 50`、`BATCH_MAX_BYTES = 900 * 1024`、`FLUSH_BUDGET = 3.5` 秒（远低于 `tf_hook.py` 8s 超时）。
- 使用基于 `http.client` 的 `_KeepAlivePoster`（支持 `http`/`https`、自定义端口、URL 路径前缀及断开自动重连一次）：
  - 默认 `POST {server}/v1/events/batch`；返回 `200` 时整批（含服务端条目级 `400/403` 与本地坏 JSON 毒丸）均视为已消费。
  - 返回 `404/405`（旧服务端）时自动切到同连接复用的逐条 `POST /v1/events`，受 `FLUSH_BUDGET` 约束；单条遇到 `400/403/413` 永久错误同样跳过，遇到 `401/429/5xx` 或网络异常则中止本轮并保留剩余队列。
- 每消费完一批立刻在 `spool.io.lock` 内重读 `spool.ndjson`，精准剥离已消费的前缀原始行（保留并发新追加行），通过同目录临时文件 + `os.replace` 原子写回（清空时 `os.unlink`）。
- `--no-spool`、`enroll` 与 `--print` 保持原行为不变。
