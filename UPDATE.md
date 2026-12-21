# UPDATE — 把现有看板更新到最新版(给开发)

> 适用场景:`tranfu-agents-app.tranfu.com` 已经在一台服务器上跑着、并经 Cloudflare Tunnel 暴露;
> 现在要更新到最新代码(新 logo / 三视图 UI / 自动探测 shim),并修复线上当前显示的
> 「**演示数据 · 未连接服务端**」问题。
>
> 最新代码在:`https://github.com/tranfu-labs/tranfu-agents-app`(main 分支)。
> **不需要谁发文件,`git pull` 即可。** 全程大概 5 分钟。

---

## 1. 拉最新代码

进服务器上的仓库目录(就是当初部署时 clone 的那个),然后:
```bash
git pull
```
> 如果当初不是用 git clone 部署的,先 `git clone https://github.com/tranfu-labs/tranfu-agents-app.git`
> 到一个目录,后续命令在该目录里执行。

## 2. 重启服务(二选一,看当初怎么起的)

**Docker:**
```bash
docker compose up -d --build
```

**systemd(裸 Python):**
```bash
npm ci --prefix frontend
npm --prefix frontend run build
sudo systemctl restart tranfu
```

## 3. 确认后端真的通了(关键 —— 线上现在卡的就是这步)

### Token Usage 从 NewAPI 升级到 Sub2API

本次升级不改 Agent 事件、shim 或 SQLite。读取真实数据的核心部署配置是 `TF_TOKEN_USAGE_SUB2API_ADMIN_KEY`，不是 `/keys` 页面里的用户消费 Key，也不需要从浏览器提取登录 Token。管理员在 `https://api.tranfu.com/admin/settings` 的「安全与认证」中创建 Admin API Key，并将其作为 Coolify Secret 配置到 TranfuAgents 的 `server` service。

推荐显式配置如下；只有 Admin Key 没有默认值且必须保密：

```bash
TF_TOKEN_USAGE_PROVIDER=sub2api
TF_TOKEN_USAGE_BASE_URL=https://api.tranfu.com
TF_TOKEN_USAGE_SUB2API_ADMIN_KEY=<仅存 Coolify Secret 的 Admin API Key>
TF_TOKEN_USAGE_SUB2API_USER_ID=1
TF_TOKEN_USAGE_TIMEZONE=Asia/Shanghai
TF_TOKEN_USAGE_MAX_CONCURRENCY=4
```

保存变量后必须重新部署 `server` service，旧容器不会自动读取新 Secret。迁移期可临时设置 `TF_TOKEN_USAGE_SUB2API_ACCESS_TOKEN`，已有的 `TF_TOKEN_USAGE_ACCESS_TOKEN` 也会被识别；正常生产部署不要设置 Access Token，Admin Key 存在时始终优先。网页登录令牌会过期，401 必须更新令牌或切换 Admin Key。不要把任何凭证写入前端、仓库变量或 Cookie。旧接口只在显式设置 `TF_TOKEN_USAGE_PROVIDER=legacy_newapi` 时作为一个发布周期内的回滚路径；Sub2API 失败不会自动切到旧平台或 Demo。

升级前先把候选 Sub2API 镜像部署到 Coolify 预发布实例，在 GitHub 手动运行 **Sub2API candidate contract gate**，填写候选镜像 digest。workflow 所选 environment 需要 `SUB2API_BASE_URL`、`SUB2API_USER_ID` 变量和 `SUB2API_ADMIN_KEY` Secret。门禁通过后才按该 digest 晋升生产，并保留上一生产 digest。

上线后检查：

```bash
curl -fsS https://你的看板/api/token-usage/status
curl -fsS 'https://你的看板/api/token-usage?days=1&time_granularity=hour'
```

`schema_version` 必须为 `2`，Key 列表非空；冷启动可短暂显示 `completeness=partial` 和“详细指标同步中”，随后刷新为 complete。`freshness=stale` 表示正在使用 24 小时内最后成功缓存。核心接口 502、空 Key、契约字段缺失或响应中出现完整 Key 时，立即回滚上一镜像 digest。

`/api/token-usage/status` 还必须返回 `configured=true`、`provider=sub2api`、`auth_mode=admin_key` 和 `error_code=null`。若 `configured=false`，优先检查 Admin Key 是否配置在正确的 `server` service；若 `auth_mode=access_token`，说明仍在使用迁移兼容凭证，尚未完成生产认证切换。

页面显示「未连接服务端」= 浏览器没拿到后端的 `/api/state`。逐条确认:

```bash
# a) 健康检查,必须返回 ok
curl http://localhost:8788/healthz

# b) 页面接口,必须返回 JSON(包含 sessions/feed/totals 等字段)
curl http://localhost:8788/api/state | head -c 200
# 注意:/api/state 与 SSE 状态流共用默认 1.5 秒服务端缓存,连续请求时 now 不一定每次变化。
# 浏览器优先连 /api/state/stream；反代不支持 SSE 时会自动回退到 /api/state。

# c) 发一条测试事件(把 <TF_KEY> 换成线上用的那个密钥)
curl -s -XPOST http://localhost:8788/v1/events \
  -H "content-type: application/json" -H "X-TF-Key: <TF_KEY>" \
  -d '{"operator":"test","runtime":"claude-code","session_id":"smoke1","status":"running","task":"联通测试","current_step":"hello"}'
```
第三条应返回 `{"ok":true,...}`。然后刷新 `https://tranfu-agents-app.tranfu.com/`,
应能看到 **test** 这个 Pod,且页面顶部**不再显示「未连接服务端」**。

## 4. 如果刷新后仍显示「未连接服务端」

多半是 **Tunnel 只把网页代理过来了,但 `/api/*`、`/v1/*` 没走到后端**,或后端没在 `localhost:8788`。检查 Tunnel 配置 `~/.cloudflared/config.yml`,确保是**整个站点**指向后端,而不是只挂了一个静态文件:

```yaml
ingress:
  - hostname: tranfu-agents-app.tranfu.com
    service: http://localhost:8788      # 指向后端服务,不是某个静态 HTML
  - service: http_status:404
```
改完重启 Tunnel:
```bash
sudo systemctl restart cloudflared      # 或 cloudflared tunnel run <隧道名>
```
再从公网验证(在任意机器上):
```bash
curl https://tranfu-agents-app.tranfu.com/healthz          # ok
curl https://tranfu-agents-app.tranfu.com/api/state | head -c 200   # JSON
curl -N https://tranfu-agents-app.tranfu.com/api/state/stream | head -n 2  # event: state
```
两条都正常,页面就会从"演示数据"切到实时数据。

## 5. 完成确认

- [ ] `curl .../healthz` 返回 ok
- [ ] `curl .../api/state` 返回 JSON
- [ ] `curl .../api/skills?days=30` 返回 JSON
- [ ] 测试事件能在看板上看到
- [ ] 页面顶部不再显示「未连接服务端」
- [ ] logo 是新的(红色图形内联)、有 Pods 看板 / Agents 列表 / SKILLS 三个标签

## 6. 本地 shim 自动更新升级注意

本版本新增 `/shims/manifest` 与 `tf_selfupdate.py`。服务端更新后,看板会显示每个 agent 上报的
shim 短版本,按三态判定:
- **current** —— 上报版本等于服务端 `/shims/manifest.version`,常态显示。
- **outdated** —— 上报了一个落后的版本,显示"旧 shim"橙色角标。
- **unknown** —— 从未上报过 `shim_version`,显示"等待客户端心跳"灰色虚线;
  常见于 2026-06 前的旧 shim(那时只在 SessionStart 通过 profile 偶尔上报),
  或是刚接入还没心跳过的新 agent。**unknown 不是"旧 shim"**——只要客户端一次心跳带上 `shim_version` 就会转 current。

现有机器还没有自更新器,需要**最后一次**通知队友重跑当前看板域名的 `install.sh`;重跑后安装器会按
manifest 全量下载并校验 shim,成功后保存 `~/.tranfu/manifest.json`,之后 Claude Code / Codex / Hermes
会在会话开始时后台自动更新 shim。新 shim 起,**每条心跳事件**都会自动顶层带上 `shim_version`
(由 `tf_report.py` 兜底注入,不再依赖 SessionStart 的 `--profile` 路径);服务端按 agent 身份
sticky 保存,后续不带这字段的心跳不会清掉它。

生效时机:
- Claude Code / Codex / Hermes:文件替换后下一次 hook 触发即生效;**当前正跑着的会话仍会显示
  unknown(进程内是旧 shim 代码)**——重启该 agent 才有新心跳带上 `shim_version`。
- OpenClaw:文件会刷新到 `~/.tranfu/openclaw/`,但需要重启 OpenClaw 才加载新版插件 JS;
  或者向 OpenClaw 进程发 `SIGUSR1` 让它热重读 `manifest.json`(只刷版本号,逻辑代码仍需重启)。

排查:
1. 看板卡片显示"旧 shim"(outdated)→ 先让该机器重跑新版 `install.sh`,再重启对应 agent。
   显示"等待客户端心跳"(unknown)→ 说明该 agent 从未上报过 `shim_version`,
   通常是旧 shim 还在跑、或新 agent 还没触发过一次 hook。让它做一次会话动作即可。
2. 本机要关闭自动更新 → 在 `~/.tranfu/tf_env.<runtime>.sh` 写 `export TF_AUTO_UPDATE=0`。
3. 自动更新失败不会破坏旧文件;检查是否没有写入 `~/.tranfu` 权限、或网络无法访问 `$SERVER/shims/manifest`。
4. 本地 `manifest.json` 版本一致但缺文件时,新版自更新器会自动补齐;补不齐通常是权限或下载失败。
5. 新版 Codex shim 会安装 `com.tranfu.codex-hook-guard` LaunchAgent,防止其它安装器只交换 Hook group
   顺序后所有 Hook 被误判 `modified`。守护只恢复已信任 hash 的完整唯一纯排列;真实新 hash 只通知用户
   打开 `/hooks`,绝不写信任配置。仍能触发 Hook 的机器会在下一次自更新进程中自动补齐;
   **升级前已经完全不执行 Hook 的机器必须重跑一次 install.sh**,因为旧自更新器已没有启动入口。

### 每日 Skill 自动更新

新版 shim 包含 `tf_skill_update.py`,默认维护一个用户级每日任务。每轮顺序固定为:

1. `tfs update --skills-only --check-only --json` 获取本轮 `outdated.path`(旧版 `tfs <= 0.7.0` 未输出 `path` 时,
   仅只读匹配本地 `~/.tfs/installed.json` 中唯一对应项,不扫描无关 project 目录);
2. 若本轮有待更新项,只把这些目标和 `~/.tfs/installed.json` 备份到 `~/.tranfu/skill-backups/<run-id>/`(无待更新项时不建空备份、不淘汰旧备份);
3. 只执行 `tfs update --skills-only --json`;
4. 保存最近结果,保留最近 3 个完整真实备份。仅当日干净成功后去重;失败或部分失败会在当天后续调度自动重试,并通过 `status --json` 的 `last_error`/`last_failed_at` 暴露诊断。

scope、runtime、版本、hash、本地修改和更新资格都由 tfs 负责,runner 不复制这些规则。更新结果不进入
Agent 遥测或看板。常用命令:

```bash
python3 ~/.tranfu/tf_skill_update.py status --json
python3 ~/.tranfu/tf_skill_update.py run --force --json
python3 ~/.tranfu/tf_skill_update.py rollback --latest
python3 ~/.tranfu/tf_skill_update.py uninstall-schedule
```

新安装会立即接好 schedule。仍能触发 Hook 的旧客户端会先下载新版 runner/selfupdate,再在下一次 Hook
补齐 schedule。要关闭,以 `TF_SKILL_AUTO_UPDATE=0` 重跑安装命令,或直接给安装命令加 `--no-auto-update-skills`;
关闭 schedule 不会删除 Skill、备份、tfs registry 或 Hook。

macOS LaunchAgent 不加载 `.zshrc` / `.bashrc`;runner 调用 tfs 时会只为该子进程把 tfs 所在 bin 目录
前置到 PATH,让 NVM 等安装的 `#!/usr/bin/env node` 找到同目录 node。状态出现 `tfs_not_found` 时先确认
`tfs` 与 `node` 的入口是否仍在同一有效 bin 目录;无需把用户 shell rc 接进后台任务。

## 7. SKILLS 统计页升级注意

本版本新增 SKILLS 顶级页与 Skill 使用统计。服务端更新后兼容旧 shim,但**只有队友重跑 install.sh 拉到新版本地 shim 后**,
Skill 调用才会开始上报 `skill` 字段,所以 SKILLS 页数据会按人逐步出现。Claude Code 走 `Skill` 工具调用;
Hermes 走 `skill_view` 工具调用;Codex 不暴露该工具调用,改由 shim 在轮次/会话结束时解析本机
rollout 文件提取,并兼容旧 `function_call` 与 Desktop `custom_tool_call exec` 命令容器(见 ADR-0016/0017)。
该升级不提供或执行批量历史回填;续聊旧会话时可随正常完整重扫自然补记。OpenClaw 没有使用边界,新版本通过原生插件从 prompt 注入块提取
并以 `mode=equipped` 记录装备态(见 ADR-0018),不与 `used` 使用态相加;SKILLS 总览只统计 `used`,
装备态只在单个 skill 详情里展示。OpenClaw 插件在 `session_end`
只排队后台 POST,不会等待网络而阻塞 agent。这几条路都需要新版本地 shim/plugin
(`tf_rollout_scan.py` 是 Codex 采集依赖文件,`~/.tranfu/openclaw/` 是 OpenClaw 插件目录,务必确认 install.sh 已拉到)。

SKILLS 页会低频读取三个只读接口:
- `GET /api/skills?days={7|30|90}`:总览(日趋势、used-only skill 主表、used-only 操作员主表、管理者 Lens、公司库采纳漏斗),响应带服务端 `Asia/Shanghai` `today`;`days=0` 不再支持。管理者 Lens 中"未收录使用占比"按当前窗口 `非公司库 used / 全部 used` 计算,`external` 与 `equipped` 不计入未收录。
- `GET /api/skill/{name}`:单 skill 详情(最近 30 天 used/equipped 分列趋势、runtime/operator 分布、最近记录),响应带服务端 `Asia/Shanghai` `today`。
- `GET /api/operator/{name}`:单操作员详情(used-only 指标、按 skill 分段趋势、skill 排行、runtime 分布、最近记录),响应带服务端 `Asia/Shanghai` `today`;人维度口径是会话×skill 去重,不是实际调用次数。

前端会以服务端 `today` 为右端铺满所选 `Asia/Shanghai` 日窗口;空白天留空槽,今日柱用"进行中"样式,悬停/点击显示当天明细与合计。

公司库漏斗依赖 tranfu-skills catalog。默认地址是
`https://github.com/tranfu-labs/tranfu-skills/releases/download/catalog/index.json`;如部署环境无法访问,可在服务端设置
`TF_SKILLS_CATALOG_URL` 指向内网镜像。拉取失败时接口仍 200,使用旧缓存并在页面标记目录缓存过期;从未成功拉取时只显示漏斗不可达,其它使用统计不受影响。

升级顺序要先更新服务端并完成 `skill_uses.mode` 迁移,再让队友重跑 `install.sh` 注册 OpenClaw 插件;顺序反过来时,
旧服务端会把 OpenClaw 装备态按旧口径记成 `used`。

查不到 Skill 数据时按这个顺序排查:
1. 队友是否重跑了当前看板域名的 `install.sh`,并重启了 Claude Code / Codex / Hermes gateway / OpenClaw。
2. 本机 `~/.tranfu/` 是否有 `tf_rollout_scan.py`(Codex 采集依赖它),以及 `~/.tranfu/openclaw/`(OpenClaw 插件);
   没有=install.sh 是旧版,服务端 shims 未更新。
3. 本机是否设置了 `TF_REPORT_SKILLS=0`。
4. 是否真的**用了/装备了**某 skill:Claude Code 要触发 `Skill` 工具调用;Hermes 要触发 `skill_view(name)`;
   Codex 要真读 `.codex|.claude/skills/<名>/SKILL.md`(只在对话里提名字、不读文件不计入);
   OpenClaw 要让该 skill 进入本会话 prompt 注入块(单 skill 详情里显示 `equipped`)。
5. (Hermes)确认 `~/.hermes/config.yaml` 的 `pre_tool_call` 已指向 `~/.tranfu/tf-hermes-hook.sh`,
   且启动 Hermes 的环境能读到 `TF_SERVER/TF_KEY/TF_OPERATOR/TF_RUNTIME`。
6. (Codex)直接验解析:`python3 ~/.tranfu/tf_rollout_scan.py --session <会话id> --print`,看是否列出 skill 名;
   `--print` 只读不 POST。若 `codex_exec` 有结果但 Desktop 主会话为空,检查本地 shim 是否已支持
   `custom_tool_call + exec + tools.exec_command(...)` 格式。
7. (OpenClaw)看本地日志:`tail -n 50 ~/.tranfu/logs/openclaw-skill.log`,确认有 `session_end` 汇总、`skillCount`、
   `postOk/postFail`;若有 `format_drift` WARN,说明注入块格式需要重新锚定。
8. 服务端 SQLite 是否已有记录:`sqlite3 tf.db 'select session_id,skill,mode,operator,day from skill_uses limit 5;'`。
9. SKILLS 总览接口是否可读:`curl https://你的看板/api/skills?days=30 | head -c 300`。

## 8. Hermes hook 诊断日志升级注意

本版本起 `shims/tf_hook.py` 为 Hermes 钩子链路落一份**常态结构化诊断日志**,默认开,
路径 `~/.tranfu/logs/hermes-hook.ndjson`。配合既有 `~/.tranfu/spool.ndjson`(只在
上报失败时写,作为离线重发队列),Hermes 漏采 skill 的排查首次有了本地证据可查。

字段一行 NDJSON,固定 8 个:

| 字段 | 内容 |
|---|---|
| `ts` | UTC ISO8601 秒精度,如 `"2026-06-25T10:23:11Z"` |
| `ev` | hook 事件名(`on_session_start` / `pre_llm_call` / `pre_tool_call` / `post_*` / `on_session_end`) |
| `tool` | `tool_name` 字符串(空表示 hook 事件无工具上下文) |
| `sid` | `session_id` 前 8 字符(脱敏) |
| `skill` | `_skill_name()` 返回值;空表示"hook 跑了 + 工具不在 SKILL_TOOLS"或"`tool_input` 取不到 name" |
| `argv_tail` | `tf_report.py` argv 末 80 字符 |
| `rc` | `tf_report.py` 退出码;`-1` = 超时或 subprocess 异常 |
| `err` | 仅 rc≠0 时填,`tf_report.py` stderr 前 80 字符或 `"timeout"` |

容量上限:双文件 5MB rotate,总占用 10MB(`hermes-hook.ndjson` + `.1`),无外部依赖。

排查 Hermes 漏采时按字段对照判定断点:

| 现象 | 大概率根因 |
|---|---|
| 文件不存在 | hook 根本没触发——`~/.hermes/config.yaml` 没合并 `pre_tool_call` 注册行,或 gateway 进程没重启 |
| 有 `pre_tool_call` 行但 `tool != skill_view` | 那次操作 Hermes 没真触发 `skill_view` 工具(或工具名字段不对) |
| 有 `tool == skill_view` 但 `skill == ""` | `_skill_name()` 没取到——`tool_input.name` 字段可能不是这个名字,抓一条原始 stdin 比对 |
| 有 `skill` 字段但 `rc != 0` | `tf_report.py` 上报失败,`err` 字段会给原因(网络 / `tf.db` 不可达等) |
| 一切正常但远端没数据 | 服务端 `tf.db` 那侧未落库,看远端日志 |

关闭方式:`~/.tranfu/tf_env.hermes.sh` 写 `export TF_HOOK_DEBUG=0`。
本日志只服务 Hermes 链路;Claude/Codex 不落本日志(它们走 `~/.tranfu/logs/hook-payload.jsonl` 按需 dump,
见 `harden-codex-skill-hook-payload` change / `TF_DEBUG_HOOK=1` 开关)。

---

完整部署/运维(备份、轮换密钥、访问控制等)见仓库 `DEPLOY.md`。
团队成员怎么接入自己的 agent 见 `QUICKSTART.md`。
