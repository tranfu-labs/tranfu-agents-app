# Proposal: spool-batch-flush

## 背景

客户端 `shims/tf_report.py` 在网络抖动或服务端短暂不可达时，会将未送达事件追加到本地 `~/.tranfu/spool.ndjson`，并在下一次事件上报前调用 `_flush_spool()` 补发。当前实现存在三个耦合缺陷：

1. **无跨进程文件锁**：多会话/高频 Hook 并发拉起多个 `tf_report.py` 进程时，所有进程同时读取并重放同一份 `spool.ndjson`。
2. **逐条短连接 + 全量结束才删文件**：每条 spool 事件单独发起一次 `urllib` 短连接 `POST /v1/events`，只有全部行发送完毕才 `os.remove(SPOOL)`。一旦 spool 积压超过约 30~50 条，单次 flush 必然超过 `tf_hook.py` 的 8s 子进程超时被强杀，spool 文件纹丝不动，下一次 Hook 又从第 1 条重头重放，形成持续 44 req/s + 上千 `TIME_WAIT` 的重放风暴。
3. **无服务端批量采集端点**：即使客户端串行化，单条逐发在积压上百条时仍受限于 RTT 与连接开销。

## 目标

1. **服务端新增 `POST /v1/events/batch`**：接收 `{"events": [...]}`（上限 `1 MiB` / `100` 条），与 `POST /v1/events` 100% 复用鉴权、身份归一化、`skill_uses`、profile、sticky `shim_version`、synthetic heartbeat 守门与去重逻辑；单次锁与单 SQLite 事务内按条目 `SAVEPOINT` 隔离非法事件，避免队头阻塞。
2. **客户端 `shims/tf_report.py` 双锁 + 有界分批 + 批量优先 + Keep-Alive 回退**：
   - 使用 POSIX `fcntl.flock` 双锁（非阻塞 `spool.flush.lock` 去重并发 flusher；短超时 `spool.io.lock` 仅包裹文件读写，绝不跨网络持有），防止重放风暴并保证不丢失并发追加的新事件。
   - 每批最多 50 条、flush 预算 2.5s、单次调用总墙钟预算 6.0s（严格低于 8s Hook 超时）；每批消费后立刻在 `spool.io.lock` 内精准截断前缀并用同目录临时文件 + `os.replace` 原子写回。
   - 优先调用 `POST /v1/events/batch`；老服务端返回 `404/405` 或整批 `413` 时自动降级到 `http.client` Keep-Alive 复用单连接的逐条 `POST /v1/events`；坏 JSON 与条目级永久错误（`400/403/413`）直接跳过，防止毒丸卡死队列。
3. **双向平滑兼容**：新客户端兼容旧服务端，新服务端兼容旧客户端，shim 严格零第三方依赖、静默不抛错。

## 非目标

- 不引入本机常驻发送守护进程（路线 B）。
- 不修改现有 Hook 触发口径或 Skill 采集逻辑。
- 不修改前端看板 UI。
