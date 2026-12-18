# Crypto Signal 修复与重构实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修复密钥泄漏、行情源不可用、旧数据出信号、回填未来函数、并发冲突、接口与文档不一致、部署目录冲突等问题，统一 V2 数据链路、文档与回归测试。

**Architecture:** 保持 FastAPI + SQLite + APScheduler 单进程结构不变，按代码热点分批改造：先建立数据库路径隔离与版本化迁移、测试基线；再加固配置/认证；随后重写交易所适配与采集链路；再修流水线状态、AI、快照、日志；再做交易/计算/接口校验；最后做部署、前端 UI、文档与全量验证。

**Tech Stack:** Python 3.11, FastAPI, SQLite, ccxt, pandas, APScheduler, pytest, Docker Compose, nginx, Cloudflare。

---

## 已确认决策

- 单人使用；程序只作为下单参考，不是自动下单器；某些时段无法查看可接受。
- P0-2 2FA 初始化密钥按 IP 存储：不修改，文档记录“首次 2FA 初始化完成前不要暴露公网”。
- P0-3 仅在 `/api/auth/setup`、`/api/auth/login` 下发 `session_id` Cookie 时增加 `secure=True`；其余会话逻辑不改。
- P0-4/P0-5：备用源按候选交易所逐次尝试；每个候选一次刷新只请求一次，不重试；切换条件包括初始化/load_markets 失败、请求异常、空数据、数据不足；成功价格要求 `price is not None and price > 0`；结果和信号标注实际交易所 `data_source`。
- P0-6：本次采集失败的币种立即输出 `status: "stale_data"`；采集成功但最新已收盘 30m `close_time` 距今超过 3 小时同样 `stale_data`；不出策略、不调 AI、不生成仓位计划。
- P0-7：1D 与 30m 回填都丢弃未完成 K 线，1D 丢弃当天未完成日线；聚合层只使用已收盘 K 线；`_is_cold_start` 增加中间缺口检测；数据不足时记录上次回填时间，冷却 1 小时（`COLD_START_COOLDOWN_SECONDS = 3600`，存 `metadata` key `cold_start_last:{symbol}`）。
- P0-8：所有流水线入口统一 `try_start`；早报锁占用时最多 10 分钟后重试 1 次，仍失败则跳过；1D 聚合与流水线冲突时最多等待 10 分钟重试 1 次，仍冲突则跳过；`execute_pipeline` 使用 owner/token 只重置自己的运行状态。
- P0-9：数据目录 `${HOME}/crypto-signal-data:/app/data`（root 下 `/root/crypto-signal-data`）；端口 `127.0.0.1:8000:8000`，宿主机 nginx 反代；删除 `docker-compose.override.yml`；Dockerfile `CMD` 改为 `uvicorn news:app --host 0.0.0.0 --port 8000`；新增 `.dockerignore`；非 root 用户暂不处理。
- P1-1：`/api/signals/status` 返回 `is_running`、`current_step`、`version`、`latest_version`、`last_error`；初始步骤 `0/6 准备中`，统一 6 步文案。
- P1-2：所有代码完成后统一重写 `SCHEMA.md`、`README.md`、新增 `docs/ARCHITECTURE.md`，中文；`UPGRADE_V2.0.md` 标注历史。
- P1-3：取消 AI 缓存，每次刷新直接调用 AI；每次按币种分别调用；`ai_cache` 表保留但业务不使用；`AICacheManager` 早报功能保留。
- P1-4：1D 回填与保留期限 1095 天；通用时间推进分页；1D 回填 Binance 不足时尝试 OKX 并选有效 bar 最多结果；30m 回填不足按 P0-6 不出策略；`/api/signals/periods` 依次使用 `klines_1d` → 30m 临时聚合 1D → 空数据；新增 `data_status`、`bars_count`、`warning`；MA 样本不足返回 `null`。
- P1-5：`plan_rules` 支持 API + 管理页编辑并校验；测试 LLM 后端对空/脱敏 Key 回退已保存真实 Key，前端加载不填脱敏 Key、留空保持不变；URL 仅允许 http/https。
- P1-6：交易关联计划严格校验（symbol、方向），`symbol` 去空格转大写，`leverage` 可空但 `>0 && <=200`，`note` 最长 500；`result_json` 回填 `plan_id`；`append_trade_event` 使用 `BEGIN IMMEDIATE`。
- P1-7：`get_next_version` 取文件与 DB 最大版本 + 1；`signal_snapshots` 增加 `result_json` 保存完整结果（依赖 P2-3 迁移框架）；`storage.save_config` 原子写并提供 `update_config` 锁内读改写；`append_history` 使用唯一临时文件。
- P1-8：`scripts/dry_run.py` 改 V2 且输出到系统临时目录，不写生产文件/DB；保留指标函数，删除/弃用旧信号函数及 `collectors.run_collection/collect_market_data`；更新测试。
- P1-9：RSS 链接仅保留 http/https（后端清洗 + 前端 `safeUrl`）；历史写 `sentiment`（优先 AI 情绪标签，其次恐慌贪婪）；401/404 隐藏交易区、关闭表单、清空 `STATE.plan`。
- P2-1：不可计算指标统一转 `None`；输出层递归清洗 NaN/Infinity 为 `None` 并 `allow_nan=False`。
- P2-2：日志 `DATA_DIR/app.log`，`RotatingFileHandler` 5MB×3，保留 stdout；`/api/admin/logs` 流式只留最后 50 行。
- P2-3：`DatabaseManager` 按 `Path(db_path).resolve()` 缓存实例并增加 `close()`；版本化迁移；`SCHEMA_VERSION=4`。
- P2-4：按 TDD 修现有 5 个失败测试并补回归测试；每测试独立临时数据目录；外部请求全 mock；Windows 下 mock `os.chmod`；增加本地校验脚本。
- P2-5：`deploy.sh` 保留 `git reset --hard origin/${BRANCH}`；健康检查超时输出 `docker compose logs --tail=80` 并以非零退出。
- P2-6：`/api/signals/periods` 参数校验（period/symbol）返回 400；`/api/morning-report` date 校验 400、未找到 404；对外 500 不暴露原始异常。
- P2-7：`/api/signals/analyze` 对齐主流水线：symbol 必须在配置 symbols，period 合法校验，拉实时价、新鲜度检查、附加 realtime、无缓存 AI、统一错误；`data_source` 固定 `"db"`，实时来源由 `realtime.exchange` 表示；清理 AI 缓存方法命名。

---

## 批次与依赖

| 批次 | 内容（按顺序） |
|---|---|
| 0 | P2-3 → P2-4 基线测试 |
| 1 | P1-7 storage → P0-1 → P1-5 → P0-3 |
| 2 | P0-4 → P0-5 → P0-7 → P0-6 → P1-4 → P2-6 → P1-9 后端 RSS |
| 3 | P0-8 → P1-1 → P1-3 → P1-7 runner → P1-9 历史 sentiment → P2-2 |
| 4 | P1-6 → P1-8 → P2-1 → P2-7 |
| 5 | P0-9 → P2-5 → `news.py` UI 集中修改 |
| 6 | P1-2 文档 → 全量验证 → 生产部署（备份后短暂停旧起新） |

不可并行修改同一文件的条目：`pipeline/kline_collector.py`、`pipeline/runner.py`、`server.py`、`database.py`、`pipeline/collectors.py`、`news.py`、`tests/conftest.py`、`tests/test_e2e.py`、`tests/test_math_engine.py`。

## 验收

- `python -m pytest tests/ -q` 全部通过
- `python -m compileall server.py news.py database.py auth.py storage.py pipeline scripts`
- `docker compose config` 校验端口 `127.0.0.1:8000:8000`、卷 `${HOME}/crypto-signal-data:/app/data`
- Docker 构建上下文不含 `data/`、`app.log`、`.git`
- 手动链路：2FA → 登录 → `/news` → 刷新 → 仓位计算 → 下单记录 → 平仓复盘
- 异常链路：Binance 失败走 OKX；全部失败输出 `stale_data/no_realtime`，不展示误导策略
