# Crypto Signal 4.0 实施计划（OOD 架构 + R1–R4）

## 目标

基于 v3.0sp 渐进绞杀重构，采用 OOD（dataclass + Protocol，无新增依赖），保留 `server:app` / `news:app` 入口，通过 `engine_mode`（legacy/v4/auto）切换，auto 初始化失败回退 legacy。两引擎共享同一 SQLite 与 data 目录。

## 架构

- `app/domain`：模型（dataclass）与接口（Protocol），禁止 import fastapi/starlette/pydantic/sqlite3/ccxt/httpx/apscheduler/server/news/storage/database
- `app/adapters`：交易所、SQLite 仓储、AI、配置 JSON 等基础设施适配
- `app/services`：策略流水线、AI 队列、回测、快速刷新、交易保存、早报
- `app/interfaces/http`：薄 Router；`app/bootstrap.py` 唯一组合根
- `server.py` / `news.py`：入口薄壳；旧实现迁至 `app/legacy`
- `/news` 前端 HTML/CSS/JS 拆分模块

## R1

- 双策略：4H 波段（保留，趋势冲突仅提示） + 纯 1H 短线（EMA9/21/55、ADX>=20、RSI/MACD/BOLL/ATR，独立 `plan_rules_1h`）
- 衍生品测试版：资金费率 + OI（可选多空比），失败不阻塞，`derivative_snapshots` 存储，展示+软评分，`derivatives_veto_enabled` 默认 false
- 调度：每小时 HH:01 流水线；1D 聚合 00:00；早报 00:15（不重跑流水线，读取最近成功流水线与已完成 AI）；小时任务遇占用 10 分钟后最多重试一次
- AI 持久队列：阶段式，`ai_jobs` 单 worker，同版本先 4H 全部币种再 1H；重启未完成任务标 error；新版本入队旧 pending/running 标 error（superseded_by_new_version）
- `/api/signals/status` 增加 `ai_queue` 摘要；信号带每模式/币种 AI 状态

## R2

- 按 `trade_plans` 中系统原始计划回测，单笔，不做实际交易对比/汇总
- 日期查询 UTC+8 范围，仅有关联 `trades` 的 `trade_plans`
- 30m K 线，保留/回填 90 天；使用 DB K 线；若 DB 未覆盖计划时间返回 `data_not_ready`
- 扫描起点：计划创建后下一根完整 30m；market 立即按 entry_price 成交；limit 触价成交；先触 SL/TP1（TP2 不判定）；同根 K 线触发 SL/TP1 标结果不确定并展示两种；未成交/进行中状态；忽略手续费/滑点/强平；MAE
- 服务端 `backtest_cache` 30 分钟，key=`plan_id:symbol`
- 入口：交易记录 plan_id 点击回测；策略建议弹窗按 UTC+8 日期范围查计划

## R3

- 点击计算快速刷新：行情+实时价+只重算当前模式，不采集 RSS/不调 AI，K 线只内存不写库
- 等待小时流水线最多 180 秒，超时 409
- 不写 latest_signal/snapshot/klines/trade_plans；返回 plan + signal_doc + refreshed_at + refresh_status；保留旧 AI 并标注
- 部分实时价失败标 no_realtime；全部失败或 K 线失败整体失败
- 保存交易时才事务写 trade_plans + trades + 首事件；`plan_created_at` 用计算时间

## R4

- 迁移 v5：`trade_plans.strategy_mode`、`derivative_snapshots`、`ai_jobs`、`backtest_cache`
- 配置：`engine_mode`、`plan_rules_1h`、`enable_derivatives`、`derivatives_veto_enabled`
- 前端 `/news` 模块化：1H/4H 切换（默认 4H，localStorage）、AI 状态、衍生品测试版、回测弹窗、策略日期查询、快速刷新
- 测试全 mock 外网；架构约束测试；旧 v3 测试保留在 legacy 模式通过
- 版本 v4.0
