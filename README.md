# Crypto Signal Backend

> 当前版本：**v4.0**

个人私用的无头加密货币量化信号、仓位试算与下单记录系统。不包含独立看盘前端，提供：

- 标准化信号文件 `data/latest_signal.json`
- 管理面板 `/manage-panel`
- 数据看板 `/news` 与历史信号 `/news/history`

> 程序只作为下单参考，不是自动下单器。部分时段交易所不可用时会明确提示 / 不给出策略。

## 特性

- **OOD 分层架构 + 渐进绞杀**：`app/domain`（dataclass/Protocol）、`app/adapters`、`app/services`、`app/interfaces`；`server.py`/`news.py` 保留为入口薄壳
- **引擎智能切换**：`engine_mode = legacy / v4 / auto`（环境变量 `CRYPTO_ENGINE_MODE` 优先）；`auto` 启动失败自动回退 legacy；两引擎共享同一数据库与 data 目录
- **双策略模式**：4H 波段（EMA21/55/144+ADX+1H 时机）与纯 1H 短线（EMA9/21/55+ADX+RSI/MACD/BOLL+ATR）；`/news` 顶部 1H/4H 切换，默认 4H 并记忆选择
- **独立规则**：`plan_rules`（4H）与 `plan_rules_1h`（1H）；4H 与 1H 强反向时仅提示“趋势冲突”，1H/衍生品保护多空对称
- **衍生品测试版**：资金费率 + OI（可选多空比），失败不阻塞；`derivative_snapshots` 落库；默认仅展示+软评分，`derivatives_veto_enabled` 默认关闭
- **每小时调度**：`HH:01` 数据+双策略；1D 聚合 `00:00`；早报 `00:15`（不再重跑流水线，只读取最近成功流水线和已完成 AI 结果）
- **AI 持久队列**：`ai_jobs` 单 worker，同版本先 4H 全部币种再 1H；状态 `pending/running/done/error`；重启未完成任务标 error 等下次整点重新入队
- **单笔策略回测**：以已保存的系统原始计划为基准，用 30m K 线回放；TP1/SL、同根不确定、未成交/进行中、MAE；服务端 30 分钟缓存
- **点击计算快速刷新**：拉取最新 30m K 线（仅内存）+ 实时价 + 只重算当前模式，不写数据库/信号/计划；保留旧 AI 并标注；仅在保存交易时原子写入 `trade_plans` + `trades`
- **碎片/泄露防护**：管理配置接口只返回白名单字段；配置原子写；日志 5MB×3 轮转；JSON NaN/Infinity 清洗
- **前端模块化**：`/news` 的 HTML/CSS/JS 拆分到 `app/interfaces/web/news/`
- **测试**：外网全 mock + 架构约束测试（domain 不得 import 基础设施）+ 临时数据库隔离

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
├── app/                      # v4.0 OOD 实现
│   ├── bootstrap.py          # 组合根 / engine_mode 切换 / auto 回退
│   ├── config.py             # 配置与引擎模式
│   ├── container.py          # 手工依赖注入
│   ├── domain/               # dataclass 模型、Protocol、策略、服务
│   ├── adapters/             # 交易所、衍生品、SQLite 仓储、AI、market data
│   ├── interfaces/           # FastAPI 路由、模块化 /news 前端
│   ├── scheduler/            # HH:01 / 00:00 / 00:15 UTC 调度
│   └── legacy/               # v3.0sp 实现（保留一个版本周期用于回滚）
├── server.py                 # 入口薄壳：server:app
├── news.py                   # 入口薄壳：news:app
├── auth.py                   # 2FA 会话（兼容包装）
├── storage.py                # 配置中心（兼容包装）
├── database.py               # SQLite + 版本化迁移（SCHEMA_VERSION=5）
├── json_utils.py             # NaN/Infinity 清洗
├── netutil.py                # 代理/httpx 辅助
├── pipeline/                 # 遗留兼容包装 + 采集/指标/策略辅助模块
├── scripts/
│   ├── dry_run.py            # 隔离临时目录干跑
│   └── check.py              # pytest + compileall 本地校验
├── tests/                    # pytest（旧 v3 回归在 legacy 引擎，新功能测 v4）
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
| GET | `/api/signals/status` | `is_running` / `current_step` / `version` / `latest_version` / `last_error` / `ai_queue` |
| GET | `/api/signals` | 完整最新信号（`strategies.4h` / `strategies.1h` + 旧字段兼容） |
| GET | `/api/signals/schema` | 返回 SCHEMA.md |
| GET | `/api/signals/periods` | 多周期 OHLCV + 指标（含 `data_status`/`bars_count`/`warning`） |
| POST | `/api/signals/analyze` | 按需 AI 分析（与主流水线一致，无缓存） |
| GET | `/api/morning-report` | 每日早报（`date=YYYY-MM-DD`） |
| POST | `/api/plans/compute` | 快速刷新当前模式并计算临时仓位计划（不落盘） |
| GET | `/api/plans?start_date=&end_date=` | UTC+8 日期范围查询已保存且有交易关联的系统计划 |
| POST | `/api/plans/{id}/backtest` | 单笔 30m 回测（30 分钟服务端缓存） |
| POST | `/api/trades` | 保存实际开仓（可携带系统原始计划，原子写 trade_plans+trades） |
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
- `plan_rules`：4H 仓位规则覆盖（可在管理面板编辑）
- `plan_rules_1h`：1H 短线仓位规则覆盖（可在管理面板编辑）
- `enable_derivatives`：衍生品测试版开关（默认 true）
- `derivatives_veto_enabled`：拥挤度否决开关（默认 false）
- `engine_mode`：`auto` / `v4` / `legacy`（重启生效；环境变量 `CRYPTO_ENGINE_MODE` 优先）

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
