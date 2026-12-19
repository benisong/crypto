# 前端与 API 对接文档（SCHEMA.md）

> **v4.0 更新摘要**
>
> - `latest_signal.json` 增加 `strategies: { "4h": {signals, ai_analyses, ai_status}, "1h": {...} }`；旧 `signals` / `ai_analyses` 保留并等同 `strategies["4h"]`
> - `/api/signals/status` 增加 `ai_queue`（pending/running/done/error/current）与 `active_engine`
> - `POST /api/plans/compute` 改为快速刷新当前策略模式（请求增加 `strategy: "4h"|"1h"`），返回 `{plan, signal_doc, refreshed_at, refresh_status}`；**不写数据库/信号/计划**，仅保存交易时写 `trade_plans`
> - 新增 `GET /api/plans?start_date=&end_date=`（UTC+8 日期范围，仅有关联 trades 的计划）
> - 新增 `POST /api/plans/{plan_id}/backtest`（30m 单笔回测，30 分钟服务端缓存，结果状态含 `tp1/sl/uncertain/unfilled/open/data_not_ready`）
> - `POST /api/trades` 可携带 `plan` + `plan_created_at`，原子写入 `trade_plans` + `trades` + 首条事件
> - 配置新增 `plan_rules_1h`、`enable_derivatives`、`derivatives_veto_enabled`、`engine_mode`
> - `klines_30m` 保留/回填期限改为 90 天；1D 保留 1095 天
> - 调度：每小时 `HH:01`、1D `00:00`、早报 `00:15` UTC

本文档描述当前版本的接口、`data/latest_signal.json` 结构、状态值与对接约定，语言统一中文。

> 除 `/health`、`/manage-panel` 和 `/api/auth/*` 中初始化/登录相关接口外，其余接口均受 2FA Cookie 保护。
> Cookie 名称 `session_id`，HttpOnly、SameSite=Lax、Secure=true（部署形态为全 HTTPS）。
> 未登录访问 `/news` 会 303 重定向到 `/manage-panel?next=/news`。

---

## 1. 接口一览

### 认证

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/manage-panel?next=` | 初始化 / 登录 / 管理面板；`next` 仅允许站内相对路径 |
| POST | `/api/auth/setup` | 首次 2FA 初始化，body `{code}`；已初始化后返回 403 |
| POST | `/api/auth/login` | 登录，body `{code}`；每 IP 每分钟 5 次，超限 429 |
| GET | `/api/auth/status` | `{authenticated, totp_initialized}` |
| POST | `/api/auth/logout` | 登出并删除 Cookie |

### 管理接口（需登录）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/admin/config` | 返回安全配置字段；**不返回** `totp_secret`、`session_secret`；`llm_api_key` 脱敏 |
| POST | `/api/admin/config` | 更新配置；返回 `{"success": true}` |
| POST | `/api/admin/test-llm` | 测试 LLM；`api_key` 为空或含 `*` 时使用已保存真实 Key；URL 仅允许 http/https |
| GET | `/api/admin/logs` | 返回 `DATA_DIR/app.log` 最后 50 行 |
| POST | `/api/admin/reset-totp` | body `{code}`，验证后返回 `{success, new_secret, message}` |

`GET /api/admin/config` 返回字段：

```jsonc
{
  "llm_base_url": "https://api.deepseek.com/v1",
  "llm_model": "deepseek-chat",
  "enable_ai": true,
  "symbols": ["BTC/USDT", "ETH/USDT", "SOL/USDT"],
  "atr_sl_multiplier": 1.5,
  "atr_tp_multiplier": 3.0,
  "max_funding_rate_pct": 0.05,
  "custom_rss_feeds": [],
  "market_fallback_exchanges": ["okx"],
  "llm_api_key": "sk-1****cdef",
  "plan_rules": {
    "min_adx": 25.0,
    "min_sl_dist_pct": 2.0,
    "max_sl_dist_pct": 4.0,
    "min_rr": 1.5,
    "max_loss_pct": 5.0,
    "default_margin_pct": 3.0,
    "min_margin_pct": 1.0,
    "stale_minutes": 150.0
  }
}
```

`POST /api/admin/config` 可提交字段：上述除 `llm_api_key` 脱敏值外的所有配置；`llm_api_key` 为空、未传或含 `*` 时保留旧 Key；`plan_rules` 仅可包含已知字段且需满足基本范围校验，非法返回 400。

### 信号与多周期

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/signals/refresh` | 异步刷新；202 已启动 / 409 正在运行 / 401 未登录 |
| GET | `/api/signals/status` | 轻量状态，见 §2 |
| GET | `/api/signals` | 返回 `latest_signal.json` 全文；无数据 404 |
| GET | `/api/signals/schema` | 返回本文档（`text/markdown`） |
| GET | `/api/signals/periods?symbol=&period=` | 多周期 K 线与指标，见 §5 |
| POST | `/api/signals/analyze` | 按需分析，body `{symbol, period}`，见 §6 |
| GET | `/api/morning-report?date=YYYY-MM-DD` | 每日早报；未找到 404；日期非法 400 |
| GET | `/api/plans?start_date=&end_date=` | UTC+8 日期范围查询已保存且有交易关联的系统计划 |
| POST | `/api/plans/{plan_id}/backtest` | 单笔 30m 回测（body 可选 `{symbol}`；服务端缓存 30 分钟） |

### 仓位与交易

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/plans/compute` | 仓位试算并落库，见 §7 |
| POST | `/api/trades` | 记录实际开仓，见 §8 |
| POST | `/api/trades/{id}/events` | 追加交易事件，见 §8 |
| GET | `/api/trades?status=&limit=` | 交易列表（limit 1~500） |
| GET | `/api/trades/{id}` | 交易详情，含 `events` |

### 看板与健康检查

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/news` | 数据看板 HTML（需登录） |
| GET | `/news/history` | 历史信号 JSON（需登录） |
| GET | `/health` | `{status, time}`，无需登录 |

错误响应统一格式：`{"detail": "..."}`。参数错误返回 400；未登录 401；不存在 404；内部错误 500 且不暴露原始异常字符串。

---

## 2. 异步刷新与状态接口

```
GET /api/signals/status
{
  "is_running": false,
  "current_step": "0/6 准备中",
  "version": 42,
  "latest_version": 42,
  "last_error": null
}
```

`version` 与 `latest_version` 值相同；`last_error` 为 `null` 或最近一次失败原因。

刷新期间 `current_step` 取值：

```
"0/6 准备中"
"1/6 正在采集 30m K线数据"
"2/6 正在清理过期数据"
"3/6 正在获取实时参照价"
"4/6 正在计算多周期策略"
"5/6 正在采集金融情报"
"6/6 正在生成 AI 分析"
"完成"
```

前端建议流程：

```
轮询 /api/signals/status
  → latest_version > 本地版本？
      是 → 显示「有新数据」横幅
            → 用户确认后 GET /api/signals
```

---

## 3. `latest_signal.json` 顶层结构

```jsonc
{
  "version": 42,
  "generated_at": "2026-12-18T06:01:12.345678Z",
  "collection_stats": {
    "collected_at": "...",
    "results": {
      "BTC/USDT": {
        "symbol": "BTC/USDT",
        "success": true,
        "mode": "incremental",
        "exchange": "binance",
        "bars_updated": 6
      }
    },
    "success_count": 3,
    "failure_count": 0
  },
  "cleanup_stats": {
    "klines_30m_deleted": 0,
    "klines_1d_deleted": 0,
    "ai_cache_expired": 0
  },
  "realtime_status": {
    "ok": ["BTC/USDT", "ETH/USDT"],
    "failed": ["SOL/USDT"]
  },
  "signals": { "<symbol>": { ... } },
  "ai_analyses": { "<symbol>": { ... } },
  "intelligence": {
    "fed_macro": [],
    "wall_street": [],
    "crypto_giants": [],
    "custom": []
  },
  "fear_greed": {
    "today": { "value": 55, "classification": "Greed", "timestamp": "..." },
    "yesterday": { "value": 50, "classification": "Neutral" }
  },
  "db_size_mb": 1.23
}
```

---

## 4. `signals[symbol]` — 单币种信号

### 4.1 正常信号

```jsonc
{
  "symbol": "BTC/USDT",
  "data_source": "binance",            // 实际采集 30m K 线的交易所：binance / okx / unknown
  "direction_4h": {
    "direction": "bullish",            // bullish / bearish / neutral
    "ema21": 60500.0,
    "ema55": 59200.0,
    "ema144": 57000.0,
    "adx": 28.4,                       // 不可计算时为 null
    "atr_4h": 1200.0,                  // 不可计算时为 null
    "trend_strength": "强"             // 强 / 中 / 弱 / 未知
  },
  "timing_1h": {
    "rsi": 74.2,                       // 不可计算时为 null
    "rsi_signal": "overbought",        // oversold / neutral / overbought
    "macd_hist": 41.2,
    "macd_signal": "bullish",          // bullish / bearish / null
    "bb_pct_b": 0.92,
    "bb_position": "upper",            // lower / middle / upper / null
    "bb_upper": 61500.0,
    "bb_lower": 59000.0,
    "ema21": 60480.9,
    "close": 61234.5,
    "consolidation": {
      "is_consolidating": false,
      "ma_range_pct": 1.23,
      "volume_ratio": 1.1,
      "ma5": 0, "ma10": 0, "ma20": 0
    }
  },
  "wait_for_pullback": false,
  "consolidation_breakout": false,
  "risk_levels": {
    "stop_loss": 58890.1,              // 震荡/不可计算时为 null
    "take_profit_1": 65100.0,
    "take_profit_2": 67200.0
  },
  "realtime": {                        // 仅实时价成功时存在
    "price": 61250.0,
    "source": "ticker",
    "ts": "2026-12-18T06:01:00Z",
    "exchange": "binance",
    "kline_range": "06:00-06:30",
    "position": {
      "vs_last_close_pct": 0.12,
      "vs_ema21_pct": 1.27,
      "bb_pct_b": 0.92,
      "bb_zone": "中轨-上轨",
      "vs_stop_loss_pct": 4.0,
      "vs_tp1_pct": -5.9,
      "vs_tp2_pct": -8.9
    }
  }
}
```

### 4.2 异常/降级状态

```jsonc
// 10 个采集/实时价失败
{ "symbol": "SOL/USDT", "status": "no_realtime", "error": "实时价拉取失败，暂不给出策略（非最新数据，仅供参考）" }

// 本次采集失败或最新 30m 收盘超过 3 小时
{ "symbol": "BTC/USDT", "status": "stale_data", "error": "K线采集失败，暂不给出策略：..." }

// 数据不足/策略计算失败
{ "symbol": "ETH/USDT", "error": "Insufficient 4H data" }
```

前端遇到 `error` 字段应显示异常/不可用卡片；`position_planner` 与 `/api/signals/analyze` 不会基于 `error` 信号生成交易计划或调用 AI。

### 4.3 `ai_analyses[symbol]`

```jsonc
{
  "enabled": true,
  "macro_and_fed": "...",
  "wall_street_flow": "...",
  "crypto_giants": "...",
  "market_sentiment_label": "贪婪",
  "coins": { "BTC/USDT": "..." },
  "from_cache": false,
  "error": null
}
```

AI 已禁用时 `enabled: false`；调用失败时包含 `error` 并降级；当前每次刷新直接调用 AI，不使用缓存。

### 4.4 `intelligence`

```jsonc
{
  "fed_macro": [
    {
      "title": "...",
      "link": "https://...",          // 仅保留 http/https，其余为空字符串
      "published": "2026-12-18T03:12:00",
      "tag": "[美联储]"               // [宏观] [美联储] [ETF] [机构] [监管] [快讯] [CUSTOM]
    }
  ],
  "wall_street": [],
  "crypto_giants": [],
  "custom": []
}
```

各频道按标题去重，仅保留最近约 4 小时快讯（无法解析时间的条目保留）。

---

## 5. 多周期接口

`GET /api/signals/periods?symbol=BTC/USDT&period=4h`

- `symbol`：去空格后非空，否则 400
- `period`：仅支持 `1h / 4h / 1d / 7d / 30d`，否则 400

响应：

```jsonc
{
  "symbol": "BTC/USDT",
  "period": "30d",
  "ohlcv": [[timestamp_ms, open, high, low, close, volume]],
  "indicators": {
    "ma5": 0, "ma10": 0, "ma20": 0,
    "support": 0, "resistance": 0, "current_price": 0
  },
  "data_status": "ok",                // ok / partial / no_data
  "bars_count": 36,
  "warning": "历史数据仅 36 根（目标 120 根）",
  "source": "db"                      // db / 30m_derived / none
}
```

兜底规则：

1. 优先使用 `klines_1d`
2. 1D 为空时从最近约 30 天 30m 数据临时聚合日线（`source: "30m_derived"`，`data_status: "partial"`，最多 29 个完整日）
3. 仍无数据：`ohlcv: []`，`data_status: "no_data"`
4. MA 样本不足时为 `null`，不补假数据

---

## 6. 按需分析接口

`POST /api/signals/analyze`

请求：

```json
{ "symbol": "BTC/USDT", "period": "4h" }
```

约束：

- `symbol` 必须属于配置的 `symbols`
- `period` 必须属于支持周期集合
- 复用新鲜度检查、实时价拉取、实时参照块、无缓存 AI、统一错误处理

响应：

```jsonc
{
  "symbol": "BTC/USDT",
  "period": "4h",
  "signal": {
    // 与 §4 正常信号结构一致
    "data_source": "db",              // 该接口不经过本次采集，固定为 "db"
    "realtime": { "exchange": "binance", ... }
  },
  "ai_analysis": { ... }
}
```

异常响应（HTTP 200，`ai_analysis: null`）：

```jsonc
{ "symbol": "BTC/USDT", "period": "4h",
  "signal": { "symbol": "BTC/USDT", "status": "stale_data", "error": "..." },
  "ai_analysis": null }
```

---

## 7. 仓位试算

`POST /api/plans/compute`

请求：

```json
{ "balance": 1000, "leverage": 10, "margin_pct": 0 }
```

- `balance > 0`、`leverage > 0 && <= 200`、`margin_pct >= 0`
- `margin_pct = 0` 表示使用 `plan_rules.default_margin_pct`

响应主要字段：

```jsonc
{
  "planner_version": "2026-12-17.1",
  "signal_version": 42,
  "signal_generated_at": "...",
  "created_at": "...",
  "live_prices": { "BTC/USDT": 61250.0 },
  "inputs": { "balance": 1000, "leverage": 10, "margin_pct": 0 },
  "rules": { ... },
  "decision": "trade",                 // trade / no_trade
  "best": {
    "symbol": "BTC/USDT",
    "direction": "bullish",
    "entry_type": "market",            // market / limit
    "live_price": 61250.0,
    "entry_price": 61250.0,
    "stop_loss": 58890.1,
    "take_profit_1": 65100.0,
    "take_profit_2": 67200.0,
    "margin": 30.0,
    "notional": 300.0,
    "qty": 0.004898,
    "max_loss": 11.56,
    "profit_tp1": 18.8,
    "profit_tp2": 28.2,
    "rr": 2.0,
    "sl_dist_pct": 3.86,
    "adx": 28.4,
    "capped": false,
    "notes": []
  },
  "candidates": [],
  "skips": [ { "symbol": "SOL/USDT", "reasons": ["..."] } ],
  "warnings": [],
  "plan_id": 123
}
```

所有试算都落库 `trade_plans`；`result_json` 同时包含 `plan_id`。

---

## 8. 实盘下单记录

### 8.1 创建交易

`POST /api/trades`

```json
{
  "plan_id": 123,
  "symbol": "BTC/USDT",
  "direction": "long",
  "leverage": 10,
  "note": "按计划成交",
  "open": {
    "price": 61250,
    "qty": 0.0045,
    "stop_loss": 58890,
    "take_profit_1": 65100,
    "take_profit_2": 67200,
    "fee": 0.1
  }
}
```

校验：

- `symbol` 去空格转大写，非空
- `leverage` 可选，提供时必须在 `(0, 200]`
- `note` 最长 500 字符
- 关联 `plan_id` 时：
  - 计划不存在 → 404
  - 计划不包含该 symbol → 400
  - 交易方向与计划方向不一致（`bullish→long`、`bearish→short`）→ 400
- 成功返回交易对象，包含 `state`、`planned`、`deviation`、`events` 等

### 8.2 追加事件

`POST /api/trades/{id}/events`

事件类型：`add`、`reduce`、`close`、`move_sl`、`move_tp`、`fee`、`note`。

- 第一条事件必须是 `open`
- 已平仓后只能追加 `note` / `fee`
- `reduce` / `close` 数量不能超过当前持仓
- 事件 `seq` 使用 `BEGIN IMMEDIATE` 事务原子分配

---

## 9. 最小前端示例

```html
<script>
let localVersion = 0;

async function loadSignal() {
  const data = await (await fetch('/api/signals', { credentials: 'include' })).json();
  localVersion = data.version;
  render(data);
}

setInterval(async () => {
  const s = await (await fetch('/api/signals/status', { credentials: 'include' })).json();
  if (s.latest_version > localVersion) {
    showBanner('有新数据，是否立即替换？', () => loadSignal());
  }
}, 5000);
</script>
```

---

## 10. v4.0 双策略、快速刷新与回测补充

### 10.1 信号结构

- `latest_signal.json` 顶层新增 `strategies.4h` / `strategies.1h`，各自包含 `signals`、`ai_analyses`、`ai_status`
- 1H 信号结构：`signal.strategy_mode="1h"`、`signal.direction`（含 `direction/ema9/ema21/ema55/adx/atr/trend_strength/structure/reasons`）、`timing_1h`、`risk_levels`、`derivatives`（测试版，可能 `available:false`）
- `signal.derivatives` 字段（测试版）：`available/exchange/ts/funding_rate/funding_rate_pct/open_interest/open_interest_change_pct/long_short_ratio/crowding_label/errors`
- AI 状态：`ai_status[mode][symbol]` 取值 `pending/running/done/error/skipped`
- 快速刷新后 `signal_doc.quick_refreshed_at` 与 `ai_stale: true` 表示该文档信号已刷新但 AI 仍是旧结果

### 10.2 快速刷新计算

`POST /api/plans/compute`

请求：

```json
{ "balance": 1000, "leverage": 10, "margin_pct": 0, "strategy": "1h" }
```

响应：

```jsonc
{
  "plan": {
    "plan_id": null,
    "source": "quick_refresh",
    "strategy_mode": "1h",
    "created_at": "2026-12-20T01:00:00Z",
    "decision": "trade",
    "best": { "...": "..." },
    "candidates": [],
    "inputs": { "balance": 1000, "leverage": 10, "margin_pct": 0 }
  },
  "signal_doc": { "...": "合并后的最新页面信号，未落盘" },
  "refreshed_at": "2026-12-20T01:00:00Z",
  "refresh_status": "ok"
}
```

- 不写 `latest_signal.json` / `signal_snapshots` / `klines_30m` / `trade_plans`
- 等待正在运行的每小时流水线最多 180 秒，超时 409
- 部分实时价失败币种标 `no_realtime`；全部失败或 K 线刷新失败返回 503
- 页面刷新后会回到最近一次已落盘信号

### 10.3 保存交易（系统计划 + 实际成交原子写入）

`POST /api/trades` 可携带：

```jsonc
{
  "symbol": "BTC/USDT",
  "direction": "long",
  "leverage": 10,
  "note": "...",
  "open": { "price": 100, "qty": 1, "stop_loss": 97, "take_profit_1": 106, "take_profit_2": 109, "fee": 0.1 },
  "plan": { "...快速刷新返回的 plan..." },
  "plan_created_at": "2026-12-20T01:00:00Z"
}
```

- 系统原始计划写入 `trade_plans`（`created_at` 使用 `plan_created_at`，`strategy_mode` 记录模式，`result_json` 含 `source/plan_id`）
- 实际成交写入 `trades` / `trade_events`；任一步失败整体回滚
- 兼容旧调用方式：直接传 `plan_id`（已有计划）

### 10.4 回测

`GET /api/plans?start_date=2026-12-20&end_date=2026-12-20`

- 日期按 UTC+8 解释，仅返回 `trade_plans.decision="trade"` 且关联存在 `trades` 记录的计划

`POST /api/plans/{plan_id}/backtest` body 可选 `{ "symbol": "BTC/USDT" }`

返回：

```jsonc
{
  "cached": false,
  "expires_at": "2026-12-20T01:30:00Z",
  "result": {
    "plan_id": 12,
    "symbol": "BTC/USDT",
    "strategy_mode": "1h",
    "direction": "bullish",
    "entry_type": "limit",
    "status": "tp1",             // tp1 / sl / uncertain / unfilled / open / data_not_ready / error
    "filled": true,
    "fill_elapsed_minutes": 15.0,
    "entry_price": 100.0,
    "exit_price": 106.0,
    "exit_elapsed_minutes": 45.0,
    "r_multiple": 1.5,
    "mae_pct": 1.2,
    "mae_amount": 1.2,
    "mae_r": 0.4,
    "scenarios": [],
    "message": "",
    "cached": false
  }
}
```

规则：30m K 线；从计划创建后的下一根完整 30m 开始扫描；市价单按计划入场价立即成交；限价单触价成交；先触 SL / TP1；同根 30m 同时触及 SL/TP1 返回 `uncertain` 并列出两种 `scenarios`；忽略手续费/滑点/强平；DB 最新 30m 未覆盖当前应有时返回 `data_not_ready` 且不缓存；缓存 TTL 30 分钟。

### 10.5 配置新增

`GET/POST /api/admin/config` 返回/接受：

- `plan_rules_1h`
- `enable_derivatives`（默认 true）
- `derivatives_veto_enabled`（默认 false）
- `engine_mode`（`auto` / `v4` / `legacy`，重启生效）
