# 前端对接文档（SCHEMA.md）

本文档描述后端产出文件 `data/latest_signal.json` 的完整结构，以及看盘前端的对接约定。

> 所有接口（除 `/health` 与 `/api/auth/*` 中的登录初始化相关）均受 2FA Cookie 保护。
> 浏览器中已登录 `/manage-panel` 后，直接用 `fetch('/api/signals', { credentials: 'include' })` 即可。

---

## 1. 接口一览

| 方法 | 路径 | 返回 | 说明 |
|---|---|---|---|
| GET | `/api/signals` | `latest_signal.json` 全文 | 完整信号快照 |
| GET | `/api/signals/status` | 轻量状态 | 轮询用，体积 < 200B |
| POST | `/api/signals/refresh` | `202` | 异步触发，立即返回 |
| GET | `/api/signals/schema` | `text/markdown` | 本文档 |
| GET | `/api/auth/status` | `{authenticated, totp_initialized}` | 判断是否需要登录 |
| GET | `/health` | `{status, time}` | 健康检查 |

### 1.1 异步刷新 + 版本横幅

```
前端轮询 (建议 5s)
   GET /api/signals/status
        ↓
   { is_running, current_step, latest_version, last_error }
        ↓
   latest_version > 本地已展示版本 ?
        ↓ 是
   顶部弹出横幅「有新数据，是否立即替换」
        ↓ 用户确认
   GET /api/signals   ← 替换本地数据
```

`POST /api/signals/refresh` 语义：

- `202` 已启动后台线程
- `409` 流水线正在运行（同一时间只允许一个实例）
- `401` 未登录

刷新期间 `current_step` 取值：

```
"0/3 准备中"
"1/3 正在采集盘面与四维金融情报"
"2/3 正在计算四维量化评分与风险位"
"3/3 正在生成 AI 投研简报"
"完成"
```

`last_error` 为 `null` 表示无错误，否则为最近一次失败原因字符串。

---

## 2. `latest_signal.json` 顶层结构

```jsonc
{
  "version": 42,                          // 递增整数，用于前端比对是否为新数据
  "generated_at": "2026-12-08T06:01:12.345678Z",  // ISO8601 UTC
  "signals": { "<symbol>": { ... } },     // 见 §3
  "briefing": { ... },                    // 见 §4
  "intelligence": { ... },                // 见 §5
  "fear_greed": { ... }                   // 见 §6
}
```

---

## 3. `signals[symbol]` — 单币种量化信号

### 3.1 成功时

```jsonc
{
  "symbol": "BTC/USDT",
  "data_source": "binance",               // 实际行情源（binance / 配置的备用源）
  "status": "趋势偏多·等回踩关注",
  "total_score": 62,                       // 四维综合评分，-100 ~ +100
  "current_price": 61234.5,
  "wait_for_pullback": true,               // true 表示不建议市价追单
  "entry_zone": {                          // 仅 wait_for_pullback=true 时有值，否则 null
    "entry_lower": 60120.3,
    "entry_upper": 60480.9
  },
  "risk_levels": {
    "stop_loss": 58890.1,                  // 震荡行情为 null
    "take_profit_1": 65100.0,
    "take_profit_2": 67200.0,
    "risk_reward_ratio": 2.13,
    "position_size": "轻仓试探"             // 常规仓位 / 轻仓试探 / 仅观察
  },
  "analysis": {
    "trend_4h": {
      "score": 50,                          // -50 ~ +50
      "ema21": 60500.0,
      "ema55": 59200.0,
      "ema144": 57000.0,
      "adx": 28.4,
      "trend_strength": "强",               // 强 / 中 / 弱
      "structure": "多头排列"                // 多头排列 / 空头排列 / 震荡
    },
    "momentum_1h": {
      "score": -10,                         // -50 ~ +50
      "rsi": 74.2,
      "macd_hist": 41.2,
      "bb_pct_b": 0.92,
      "ema21": 60480.9,
      "close": 61234.5
    },
    "volume": {
      "score": 20,                          // -20 ~ +20
      "volume_ratio": 1.78                  // 相对 20 周期均量
    },
    "derivatives": {
      "score": 0,                           // -50 ~ 0，仅费率超阈值时扣分
      "funding_rate_pct": 0.0123,
      "is_crowded": false
    }
  },
  "chart_data": [                           // 最近 24 根已收盘 1H K 线
    { "timestamp": 1765152000000, "close": 61000.0, "ema21": 60300.2 }
  ],
  "last_updated": "2026-12-08T06:00:00Z"
}
```

### 3.2 `status` 取值范围

| 取值 | 含义 | 前端建议 |
|---|---|---|
| `强势看多` | 四维共振，评分 > 50 | 绿色高亮 |
| `偏多` | 评分 20~50 | 浅绿 |
| `趋势偏多·等回踩关注` | 4H 多头但 1H 超买 | 蓝色 + 展示 `entry_zone` |
| `趋势偏空·等反弹关注` | 4H 空头但 1H 超卖 | 橙色 + 展示 `entry_zone` |
| `震荡观望` | 4H 结构不明确 | 灰色 |
| `偏空` | 评分 -50~-20 | 浅红 |
| `强势看空` | 评分 < -50 | 红色高亮 |

### 3.3 失败时（单币种隔离，不影响其他币种）

```jsonc
{ "symbol": "SOL/USDT", "error": "binance fetch_ohlcv failed" }
```

前端遇到 `error` 字段应显示「数据异常」占位卡片。

---

## 4. `briefing` — AI 投研简报

```jsonc
{
  "enabled": true,
  "macro_and_fed": "美联储维持利率不变，点阵图暗示……",
  "wall_street_flow": "比特币 ETF 单日净流入 3.2 亿美元……",
  "crypto_giants": "MicroStrategy 增持 5000 枚 BTC……",
  "market_sentiment_label": "贪婪",
  "coins": {
    "BTC/USDT": "四维评分 62，4H 多头排列但 1H RSI 74 已超买……"
  }
}
```

降级情况：

- AI 关闭：`{"enabled": false, "macro_and_fed": "AI 分析已禁用", ...}`
- 调用失败：追加 `"error": "<原因>"`，`coins` 内为「分析失败」占位

---

## 5. `intelligence` — 四维情报

```jsonc
{
  "fed_macro": [
    {
      "title": "美联储维持利率不变",
      "link": "https://...",
      "published": "2026-12-08T03:12:00",   // 可能为空字符串
      "tag": "[FED]"                        // [FED] [MACRO] [ETF] [GIANT] [SEC] [CUSTOM]
    }
  ],
  "wall_street": [ ... ],
  "crypto_giants": [ ... ],
  "custom": [ ... ]                          // 用户自定义 RSS
}
```

已按标题去重，仅保留最近 4 小时快讯，每频道最多约 20 条。

---

## 6. `fear_greed` — 市场情绪

```jsonc
{
  "today":     { "value": 55, "classification": "Greed", "timestamp": "1765152000" },
  "yesterday": { "value": 50, "classification": "Neutral" }
}
```

接口异常时两者均为 `null`。

---

## 7. 最小前端示例

```html
<script>
let localVersion = 0;

async function loadSignal() {
  const data = await (await fetch('/api/signals', { credentials: 'include' })).json();
  localVersion = data.version;
  render(data);           // 你的渲染逻辑
}

setInterval(async () => {
  const s = await (await fetch('/api/signals/status', { credentials: 'include' })).json();
  if (s.latest_version > localVersion) {
    showBanner('有新数据，是否立即替换？', () => loadSignal());
  }
}, 5000);
</script>
```
