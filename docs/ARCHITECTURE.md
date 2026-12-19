# 系统架构与模块说明

> 当前版本：**v4.0**（OOD 渐进绞杀重构）

## 0. v4.0 OOD 架构

- **入口**：`server.py` / `news.py` 为薄壳，调用 `app.bootstrap.create_app(include_news=...)`；保留 `server:app` 与 `news:app`
- **引擎切换**：`engine_mode = legacy / v4 / auto`（环境变量 `CRYPTO_ENGINE_MODE` 优先）；`auto` 先尝试 v4，初始化失败回退 legacy；同一时刻只运行一套 scheduler/AI worker
- **分层**：
  - `app/domain`：dataclass 领域模型、`typing.Protocol` 接口、纯策略/规则/服务；禁止 import FastAPI/starlette/pydantic/sqlite3/ccxt/httpx/apscheduler/storage/database 等基础设施
  - `app/adapters`：ccxt 交易所、衍生品、SQLite 仓储、AI 客户端、内存行情聚合
  - `app/domain/services`：双策略流水线、快速刷新、仓位计划、交易保存、回测、AI 队列、早报/维护
  - `app/interfaces/http/routers`：薄路由；`app/interfaces/web/news/`：模块化 HTML/CSS/JS
  - `app/legacy`：v3.0sp 旧实现，保留一个版本周期用于回滚；与 v4 共用同一 DB 和 data 目录
- **配置默认值**：`app/domain/rules.py`；`app/config.py` 负责从存储读取配置
- **数据库迁移**：`SCHEMA_VERSION=5`，新增 `trade_plans.strategy_mode`、`derivative_snapshots`、`ai_jobs`、`backtest_cache`
- **调度（UTC）**：小时流水线 `HH:01`、1D 聚合 `00:00`、早报 `00:15`；小时任务遇占用 10 分钟后最多重试一次
- **AI 队列**：持久化 `ai_jobs`，单 worker，同版本先 4H 全部币种再 1H；服务重启未完成任务标 error，等下次整点重新入队
- **前端**：`/news` 支持 1H/4H 切换（默认 4H、localStorage 记忆）、AI 状态、衍生品测试版展示、策略建议日期查询、单笔回测弹窗、快速刷新计算与保存交易

## 1. 总览

Crypto Signal 是单人私用的加密货币量化信号与后台管理系统。后端输出标准化的 `latest_signal.json`，通过 `/news` 提供数据看板、仓位试算和实盘下单记录。程序只作为下单参考，不是自动下单器。

运行形态：

- FastAPI 应用：`news:app` 复用 `server:app`，额外注册 `/news`、`/news/history`
- 数据库：SQLite（WAL 模式），默认位于 `CRYPTO_DATA_DIR/crypto_signal.db`
- 定时任务：APScheduler，随 FastAPI lifespan 启停
- 鉴权：TOTP 2FA + Cookie 会话
- 部署：Docker 单容器，只监听宿主机 `127.0.0.1:8000`，由本地 nginx 反向代理，Cloudflare 橙云全程 HTTPS

## 2. 模块职责

| 文件 | 职责 |
|---|---|
| `server.py` | FastAPI 网关：认证、管理配置、信号/多周期/分析接口、仓位计划、交易账本接口、管理页 HTML |
| `news.py` | `/news` 看板页面与 `/news/history` 历史接口，复用 `server.app` |
| `auth.py` | TOTP 校验、内存会话、登录限流 |
| `storage.py` | `system_config.json` 原子读写、锁内 `update_config`、API Key 脱敏 |
| `database.py` | 按路径隔离的数据库管理器、版本化迁移、事务、K 线/快照/计划/交易 CRUD |
| `json_utils.py` | JSON 安全清洗（NaN/Infinity → None） |
| `netutil.py` | 代理环境变量与 httpx/ccxt 代理辅助 |
| `pipeline/exchanges.py` | 候选交易所列表、symbol 解析、交易所实例构造 |
| `pipeline/kline_collector.py` | 30m/1D K 线采集：冷启动分页回填、增量更新、候选交易所回退、冷却 |
| `pipeline/kline_aggregator.py` | 30m��1H→4H 聚合、多周期查询、1D 空数据时从 30m 临时聚合兜底、均线/支撑阻力 |
| `pipeline/freshness.py` | K 线新鲜度检查（最新已收盘 30m 超过 3 小时视为过期） |
| `pipeline/realtime.py` | 实时参照价块构建、最新 30m 收盘价查询 |
| `pipeline/strategy_4h1h.py` | 4H 方向（EMA/ADX/ATR）+ 1H 时机（RSI/MACD/BOLL）+ 整理检测 |
| `pipeline/math_engine.py` | 纯指标计算函数（EMA/RSI/MACD/BOLL/ATR/ADX） |
| `pipeline/position_planner.py` | 仓位试算纯函数：质量门槛、现价/限价、仓位与盈亏比 |
| `pipeline/trade_ledger.py` | 交易事件流推导持仓状态、计划偏差计算 |
| `pipeline/ai_analyst.py` | OpenAI 兼容接口流式调用、提示词构造、JSON 容错提取 |
| `pipeline/ai_cache_manager.py` | AI 分析调用（无缓存）与早报生成 |
| `pipeline/runner.py` | 流水线编排、并发锁/owner、版本号、`latest_signal.json`、快照、历史 |
| `pipeline/scheduler.py` | 启动补跑、每 2 小时采集、每日 1D 聚合、每日早报、冲突延迟重试 |
| `pipeline/collectors.py` | 实时价、RSS 情报清洗、恐慌贪婪指数 |
| `scripts/dry_run.py` | 隔离临时目录干跑（不触碰生产数据） |
| `scripts/check.py` | 本地校验脚本：pytest + compileall |

## 3. 流水线

```
手动刷新 / 定时任务 / 早报
  → try_start 抢占并发锁并生成 owner token
  → 1/6 KlineCollector 采集 30m K 线（候选交易所按顺序尝试）
  → 2/6 清理过期数据
       klines_30m 保留 30 天，klines_1d 保留 1095 天，ai_cache 清理过期
  → 3/6 fetch_realtime_tickers 获取实时参照价（逐币种回退，不重试）
  → 4/6 聚合 + 策略
       采集失败或最新 30m 收盘超过 3 小时 → status="stale_data"
       实时价失败 → status="no_realtime"
       正常 → signal.data_source=实际 K 线交易所，附加 realtime 参照块
  → 5/6 采集 RSS 情报与恐慌贪婪指数
  → 6/6 AI 分析（仅对有效信号，每次刷新直接调用，无缓存）
  → 原子写入 latest_signal.json
  → 保存完整 signal_snapshots（含 result_json）
  → 追加 history_signals.jsonl（保留 100 条，含 sentiment）
```

## 4. 数据库表

| 表 | 用途 | 保留 |
|---|---|---|
| `klines_30m` | 30m K 线 | 30 天 |
| `klines_1d` | 1D K 线 | 1095 天（3 年） |
| `ai_cache` | 历史 AI 缓存表（当前业务不再使用） | 过期清理 |
| `morning_reports` | 每日早报 | 永久 |
| `signal_snapshots` | 完整信号快照（`result_json` 保存完整结果） | 永久 |
| `trade_plans` | 仓位试算记录（`result_json` 含 `plan_id`） | 永久 |
| `trades` | 实盘交易缓存状态 | 永久 |
| `trade_events` | 交易事件流（seq 原子分配） | 永久 |
| `metadata` | schema 版本、冷启动冷却时间等 | 永久 |

`DatabaseManager` 按 `Path(db_path).resolve()` 缓存实例，不同数据库路径互不影响；`_ensure_tables()` 按 `metadata.db_version` 执行版本化迁移，当前 `SCHEMA_VERSION=4`。

## 5. 定时任务

| Job ID | 触发 | 说明 |
|---|---|---|
| `startup_catch_up` | 启动后 15 秒一次 | 最新信号超过 30 分钟则补跑 |
| `30m_collection` | 每 2 小时第 1 分钟 | 30m 增量采集流水线 |
| `1d_aggregation` | 每日 UTC 00:00 | 30m→1D 聚合；与流水线互斥，冲突最多 10 分钟后重试一次 |
| `morning_report` | 每日 UTC 00:05 | 流水线 + 早报；锁占用最多 10 分钟后重试一次 |

## 6. 配置与部署

配置文件：`CRYPTO_DATA_DIR/system_config.json`（默认 `data/system_config.json`），权限 `0o600`。

主要配置字段：

- `totp_secret`、`session_secret`
- `llm_base_url`、`llm_api_key`、`llm_model`、`enable_ai`
- `symbols`、`atr_sl_multiplier`、`atr_tp_multiplier`、`max_funding_rate_pct`
- `custom_rss_feeds`、`market_fallback_exchanges`
- `plan_rules`（仓位试算阈值覆盖）

部署：

- 宿主机数据目录：`${HOME}/crypto-signal-data`（root 下为 `/root/crypto-signal-data`）
- Docker 端口：`127.0.0.1:8000:8000`
- 容器入口：`uvicorn news:app --host 0.0.0.0 --port 8000`
- 日志：`${DATA_DIR}/app.log`，5MB × 3 轮转
- 反向代理：本地 nginx → `127.0.0.1:8000`
- 发布：`./deploy.sh`（拉取代码、构建、重建容器、健康检查；失败输出日志并非零退出）

## 7. 已知限制

- 单人使用；首次 2FA 初始化完成前不要将服务暴露到公网。
- 程序只作为下单参考，不是自动下单器；某些时段因交易所不可用可能无法查看策略。
- 去掉 AI 缓存后，每次刷新会按币种分别调用 AI，耗时和 token 消耗增加。
- 30D 周期最多约 3 年数据（约 36 根），如需更长期历史需调整回填/保留期限。
- Docker 容器目前以 root 运行（单机私有部署场景）。
