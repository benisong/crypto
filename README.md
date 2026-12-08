# Crypto Signal Backend

个人私用的全功能无头加密货币量化信号与后台管理系统。不包含看盘前端 UI，只输出标准化的 `data/latest_signal.json`，供你自行迭代前端。

## 特性

- **零 .env 配置**：所有配置持久化在 `data/system_config.json`（权限 600），首次启动自动生成 `session_secret`
- **纯字符串 2FA**：无需二维码库，直接在网页展示 Base32 密钥，绑定验证器后输入动态码即可初始化
- **四维量化引擎**：4H 趋势结构 / 1H 动量位置 / 量价共振 / 衍生品拥挤度，综合评分 -100 ~ +100
- **攻守平衡**：趋势明确但短线超买时给出「趋势偏多·等回踩关注」+ 精确回调埋伏区间，而不是敷衍地「观望」
- **四维金融情报**：美联储宏观 / 华尔街机构 / 加密巨头监管 / 恐慌贪婪指数，并发抓取并去重最近 4 小时快讯
- **AI 投研简报**：OpenAI 兼容接口 + 严格 System Prompt，禁止篡改数学点位
- **异步刷新**：`POST /api/signals/refresh` 立即返回 202，前端轮询 `/api/signals/status` 比对版本号弹出横幅
- **定时任务**：APScheduler 每 2 小时整点后第 1 分钟执行；距上次手动刷新不足 30 分钟则自动跳过
- **ARM64 友好**：`python:3.11-slim`，适配 Oracle Cloud 免费 ARM 实例

## 快速开始（本地）

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# 需要通过代理访问外网时（可选）
export http_proxy=http://127.0.0.1:2080
export https_proxy=http://127.0.0.1:2080

uvicorn server:app --host 127.0.0.1 --port 8000
```

打开 http://127.0.0.1:8000/manage-panel

首次访问会显示 **Base32 密钥**，请：

1. 在验证器 App（Google Authenticator / 1Password / Authy）中选择「手动输入密钥」
2. 粘贴该密钥
3. 输入 App 生成的 6 位动态码完成初始化

初始化完成后该接口永久关闭（再次调用返回 403）。

## Docker 部署（Oracle ARM64）

```bash
chmod +x deploy.sh
./deploy.sh
```

脚本会执行 `git pull` + `docker compose up -d --build`，并打印后台管理地址 `http://服务器IP:8000/manage-panel`。

`./data` 会挂载到容器的 `/app/data`，重建容器不会丢失配置与信号历史。

## 目录结构

```
.
├── storage.py              # 配置中心（system_config.json）
├── auth.py                 # 2FA 初始化 / 登录 / 会话
├── server.py               # FastAPI 网关 + 内嵌管理面板
├── pipeline/
│   ├── collectors.py       # 盘面 + 四维情报采集
│   ├── math_engine.py      # 攻守平衡四维量化引擎
│   ├── ai_analyst.py       # AI 投研简报
│   ├── runner.py           # 流水线编排 / 版本 / 历史
│   └── scheduler.py        # APScheduler 定时任务
├── tests/                  # TestClient 全链路测试
├── scripts/dry_run.py      # 真实跑一次完整流水线
├── Dockerfile
├── docker-compose.yml
├── deploy.sh
└── SCHEMA.md               # 前端对接文档
```

## API 概览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/manage-panel` | 管理面板（初始化 / 登录 / 控制台） |
| POST | `/api/auth/setup` | 首次 2FA 初始化（成功后永久关闭） |
| POST | `/api/auth/login` | 登录（同 IP 每分钟 5 次限流） |
| GET | `/api/auth/status` | 登录状态 |
| POST | `/api/auth/logout` | 登出 |
| GET/POST | `/api/admin/config` | 读取 / 更新配置（API Key 脱敏） |
| POST | `/api/admin/test-llm` | 测试大模型连通性 |
| GET | `/api/admin/logs` | 最近 50 行日志 |
| POST | `/api/admin/reset-totp` | 验证动态码后重置 2FA |
| POST | `/api/signals/refresh` | 异步刷新，返回 202 |
| GET | `/api/signals/status` | 轻量状态（`is_running` / `current_step` / `latest_version`） |
| GET | `/api/signals` | 完整信号 JSON |
| GET | `/api/signals/schema` | 返回 SCHEMA.md |
| GET | `/health` | 健康检查 |

详见 [SCHEMA.md](SCHEMA.md)。

## 环境变量

| 变量 | 说明 |
|---|---|
| `http_proxy` / `https_proxy` | 出网代理，ccxt / httpx 会自动读取；海外 VPS 留空即可 |
| `CRYPTO_DATA_DIR` | 数据目录，默认 `<项目>/data`（容器内为 `/app/data`） |

## 备用行情源（可选）

默认只使用 Binance 永续（`BTC/USDT` 形式）。如果部署所在网络被 Binance 拒绝（HTTP 451），
可在管理面板「备用行情源」中填写 `okx`，采集器会按 `binance → okx` 顺序尝试，
并在每个币种的 `data_source` 字段中标注实际生效的交易所。

海外 Oracle VPS 直连 Binance 时保持留空即可。

## 测试

```bash
# 全链路自动化测试（2FA 初始化 → 登录 → 改配置 → 异步刷新 → 读信号）
python -m pytest tests/ -v

# 真实跑一次完整流水线（访问 Binance / RSS / FNG）
python scripts/dry_run.py
```
