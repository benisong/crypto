# Crypto Signal Backend

> 当前版本：**v3.0sp**

个人私用的无头加密货币量化信号、仓位试算与下单记录系统。不包含独立看盘前端，提供：

- 标准化信号文件 `data/latest_signal.json`
- 管理面板 `/manage-panel`
- 数据看板 `/news` 与历史信号 `/news/history`

> 程序只作为下单参考，不是自动下单器。部分时段交易所不可用时会明确提示 / 不给出策略。

## 特性

- 零 `.env` 配置：所有配置持久化在 `data/system_config.json`（权限 `0o600`，原子写入）
- 纯字符串 2FA：首次访问管理面���展示 Base32 密钥，绑定验证器后完成初始化
- 4H + 1H 策略：4H 定方向（EMA21/55/144 + ADX + ATR），1H 找时机（RSI/MACD/布林带）
- 数据采集：30m 主数据 + 1D 长期数据（3 年），支持 `binance → okx` 等候选交易所回退
- 数据质量门禁：回填过滤未完成 K 线；采集失败或 K 线过期（>3 小时）输出 `stale_data`；实时价失败输出 `no_realtime`
- 四维情报：美联储宏观 / 华尔街机构 / 加密巨头监管 / 自定义 RSS，RSS 链接仅保留 http/https
- AI 投研简报：OpenAI 兼容流式接口 + 严格提示词；当前不做 AI 缓存，每次刷新直接调用
- 仓位试算：后端按实时价校验止损/止盈与盈亏比，计算保证金/数量/最大亏损，每次试算落库
- 下单记录：事件流记录开仓、加仓、减仓、平仓、改止损/止盈、费用、备注，并计算计划偏差
- 定时任务：每 2 小时采集；每日 UTC 00:00 1D 聚合；每日 UTC 00:05 早报；冲突延迟 10 分钟最多重试一次
- 日志：`DATA_DIR/app.log`，5MB × 3 轮转；管理接口只返回最后 50 行
- 部署：Docker + 本地 nginx 反代 + Cloudflare 全程 HTTPS；服务只监听 `127.0.0.1:8000`
- 测试：pytest 全链路测试 + 外部请求全 mock + 临时数据库隔离

## 快速开始（本地）

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# 本地开发可通过代理访问外网（可选）
export http_proxy=http://127.0.0.1:2080
export https_proxy=http://127.0.0.1:2080

uvicorn news:app --host 127.0.0.1 --port 8000
```

打开 `http://127.0.0.1:8000/manage-panel`：

1. 首次访问展示 Base32 密钥，在验证器 App 中手动输入
2. 输入 App 生成的 6 位动态码完成初始化
3. 初始化完成后该接口永久关闭（再次调用返回 403）

> 安全提示：首次 2FA 初始化完成前，不要把服务暴露到公网。

## Docker 部署

部署形态（当前生产约定）：

- 服务器以 root 运行 `deploy.sh` 一键部署
- 数据目录：`${HOME}/crypto-signal-data`（root 下为 `/root/crypto-signal-data`）
- 容器端口映射：`127.0.0.1:8000:8000`，仅本机可访问
- 容器入口：`uvicorn news:app --host 0.0.0.0 --port 8000`
- 本地 nginx 反向代理到 `127.0.0.1:8000`，Cloudflare 橙云 + HTTPS
- 日志：`/root/crypto-signal-data/app.log`

```bash
chmod +x deploy.sh
./deploy.sh
```

`deploy.sh` 流程：

1. 检查 docker / docker compose
2. `git fetch --all --prune` + `git reset --hard origin/main`
3. 创建并 `chmod 700 ${HOME}/crypto-signal-data`
4. 如果检测到旧版 `./data` 中有已初始化的 `system_config.json`，而 `${HOME}/crypto-signal-data` 没有有效 TOTP 配置，则停止容器、备份当前数据目录并自动迁移旧数据
5. `docker compose up -d --build`
6. 等待 `/health` 就绪；超时则输出 `docker compose logs --tail=80` 并退出非零

`.dockerignore` 会排除 `.git`、`data/`、`app.log`、测试与缓存，避免本地数据/密钥进入镜像。

## 目录结构

```
.
├── server.py                 # FastAPI 网关 + 内嵌管理面板
├── news.py                   # /news 看板 + /news/history
├── auth.py                   # 2FA 初始化 / 登录 / 会话
├── storage.py                # 配置中心（原子写/update_config）
├── database.py               # SQLite：K 线、缓存、快照、计划、交易、迁移
├── json_utils.py             # NaN/Infinity 清洗
├── netutil.py                # 代理/httpx 辅助
├── pipeline/
│   ├── exchanges.py          # 交易所候选、symbol 解析
│   ├── kline_collector.py    # 30m/1D 采集、分页���填、交易所回退、冷却
│   ├── kline_aggregator.py   # 30m→1H→4H 聚合、多周期查询、兜底聚合
│   ├── freshness.py          # K 线新鲜度检查
│   ├── realtime.py           # 实时参照价块
│   ├── strategy_4h1h.py      # 4H+1H 策略
│   ├── math_engine.py        # 指标计算（EMA/RSI/MACD/BOLL/ATR/ADX）
│   ├── position_planner.py   # 仓位试算规则与计算
│   ├── trade_ledger.py       # 交易事件流与偏差
│   ├── ai_analyst.py         # LLM 调用与提示词
│   ├── ai_cache_manager.py   # AI 分析与早报（无缓存）
│   ├── runner.py             # 流水线编排/并发/版本/历史
│   ├── scheduler.py          # 定时任务与冲突重试
│   └── collectors.py         # 实时价、RSS 情报、恐慌贪婪指数
├── scripts/
│   ├── dry_run.py            # 隔离临时目录干跑
│   └── check.py              # pytest + compileall 本地校验
├── tests/                    # pytest 测试（全 mock 外网）
├── docs/
│   ├── ARCHITECTURE.md       # 架构与模块说明
│   └── superpowers/plans/    # 实施计划
├── Dockerfile
├── docker-compose.yml
├── deploy.sh
├── SCHEMA.md                 # 前端/API 对接文档（中文）
└── requirements.txt
```

## API 概览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/manage-panel` | 管理面板（初始化/登录/控制台） |
| POST | `/api/auth/setup` | 首次 2FA 初始化（成功后永久关闭） |
| POST | `/api/auth/login` | 登录（同 IP 每分钟 5 次限流） |
| GET | `/api/auth/status` | 登录状态 |
| POST | `/api/auth/logout` | 登出 |
| GET/POST | `/api/admin/config` | 读取/更新配置（不回传 TOTP/session 密钥；API Key 脱敏） |
| POST | `/api/admin/test-llm` | 测试大模型连通性（支持已保存 Key） |
| GET | `/api/admin/logs` | 最近 50 行日志 |
| POST | `/api/admin/reset-totp` | 验证动态码后重置 2FA |
| POST | `/api/signals/refresh` | 异步刷新，返回 202 |
| GET | `/api/signals/status` | `is_running` / `current_step` / `version` / `latest_version` / `last_error` |
| GET | `/api/signals` | 完整最新信号 |
| GET | `/api/signals/schema` | 返回 SCHEMA.md |
| GET | `/api/signals/periods` | 多周期 OHLCV + 指标（含 `data_status`/`bars_count`/`warning`） |
| POST | `/api/signals/analyze` | 按需 AI 分析（与主流水线一致，无缓存） |
| GET | `/api/morning-report` | 每日早报（`date=YYYY-MM-DD`） |
| POST | `/api/plans/compute` | 仓位试算并落库 |
| POST | `/api/trades` | 记录实际开仓 |
| POST | `/api/trades/{id}/events` | 追加交易事件 |
| GET | `/api/trades` | 交易列表 |
| GET | `/api/trades/{id}` | 交易详情（含事件） |
| GET | `/news` | 数据看板（需 2FA Cookie） |
| GET | `/news/history` | 历史信号（需 2FA Cookie） |
| GET | `/health` | 健康检查 |

完整字段、请求/响应示例与状态码见 [SCHEMA.md](SCHEMA.md)。

## 环境变量

| 变量 | 说明 |
|---|---|
| `http_proxy` / `https_proxy` | 出网代理，ccxt / httpx 自动读取；海外 VPS 留空即可 |
| `CRYPTO_DATA_DIR` | 数据目录，默认 `<项目>/data`（容器内挂载到 `/app/data`） |

## 配置项

`data/system_config.json`：

- `totp_secret`、`session_secret`
- `llm_base_url`、`llm_api_key`、`llm_model`、`enable_ai`
- `symbols`：监控币种
- `atr_sl_multiplier`、`atr_tp_multiplier`
- `max_funding_rate_pct`
- `custom_rss_feeds`：`[{url, tag}]`
- `market_fallback_exchanges`：例如 `["okx"]`
- `plan_rules`：仓位规则覆盖（可在管理面板编辑）

## 备用行情源

默认主源为 Binance 永续。配置 `market_fallback_exchanges: ["okx"]` 后：

- 30m/1D K 线采集在初始化失败、请求异常、返回空数据或数量不足时切换到下一个候选交易所
- 每个候选交易所在一次刷新中只请求一次，不做额外重试
- 1D 回填会在候选交易所中选择有效数据最多的结果
- 实时价按币种逐个尝试候选交易所，成功记录实际 `exchange`

## 测试

```bash
# 全量测试（不访问外网）
python -m pytest tests/ -q

# 本地校验脚本（pytest + compileall）
python scripts/check.py

# 真实干跑（使用临时数据目录，不触碰生产数据）
python scripts/dry_run.py
```

## 已知限制

- 单人使用；首次 2FA 初始化完成前不要暴露公网。
- 程序只作为下单参考，不自动下单。
- 取消 AI 缓存后，每次刷新按币种分别调用 AI，耗时与 token 消耗增加。
- 1D 历史保留 3 年；30D 周期约 36 根，若需更多需调整回填/保留期限。
- 容器当前以 root 运行。
- `/news` 仅在以 `news:app` 启动时注册（Docker 默认入口已统一为 `news:app`）。
