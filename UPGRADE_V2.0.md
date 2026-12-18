# Crypto Signal V7 → 2.0 升级完成报告

> **历史文档说明**：本文档记录当时的 V2.0 升级过程，部分模块、流程、接口与数据保留期限已随后续迭代变化。当前实现请以 `README.md`、`SCHEMA.md`、`docs/ARCHITECTURE.md` 为准。

## 升级概览

成功完成从 JSON 文件存储到 SQLite 数据库的架构升级，实现多周期 K 线聚合引擎、智能 AI 缓存和 Docker 数据持久化。

---

## 一、已完成的工作

### 1. 新增核心模块（5 个）

#### `database.py` - 数据库管理层
- SQLite 连接管理（线程安全，WAL 模式）
- 5 张表：klines_30m, klines_1d, ai_cache, morning_reports, metadata
- UPSERT 防重复机制
- 自动清理过期数据（30m: 30天，1d: 90天）
- 事务上下文管理器

#### `pipeline/kline_collector.py` - L1 原子采集
- 冷启动历史回填（365天 1d + 7天 30m）
- 增量采集最近 6 根 30m K 线
- Binance 速率限制（200ms 间隔）
- 异常隔离与并发采集

#### `pipeline/kline_aggregator.py` - L2 聚合引擎
- 30m → 1H → 4H 实时聚合（SQL 窗口函数）
- 多周期查询接口（1h/4h/1d/7d/30d）
- 趋势指标计算（MA5/10/20，支撑阻力位）

#### `pipeline/strategy_4h1h.py` - 4H+1H 策略
- 4H 定方向（EMA21/55/144 + ADX）
- 1H 找时机（RSI + MACD + 布林带）
- 整理检测（MA 紧密度 + 成交量萎缩）
- ATR 风险位计算（止损/止盈）

#### `pipeline/ai_cache_manager.py` - AI 缓存管理
- 1 小时 TTL 缓存（cache_key: symbol:period:hash:hour）
- 每日早报生成（UTC 00:00）
- Top 5 信号排序
- 自动清理过期缓存

---

### 2. 重构现有模块（3 个）

#### `pipeline/runner.py` - 流水线编排
**新流程**：
```
步骤 1: L1 采集 30m K线
步骤 2: 清理过期数据
步骤 3: L2 聚合 + 策略计算
步骤 4: 采集金融情报
步骤 5: AI 分析（带缓存）
```

**关键改动**：
- 初始化 DatabaseManager
- 替换 `run_collection()` 为 `KlineCollector`
- 替换 `generate_signal()` 为 `Strategy4H1H.generate_signal()`
- 添加数据库大小监控

#### `pipeline/scheduler.py` - 定时任务
**新增 3 个定时任务**：
1. 每 2 小时 (Cron: `*/2:01`): 30m 增量采集
2. 每日 00:00 (Cron: `0:00`): 1D 聚合
3. 每日 00:05 (Cron: `0:05`): 早报生成

#### `server.py` - API 扩展
**新增 3 个端点**：

1. **`GET /api/signals/periods`**
   - 参数：`symbol`, `period` (1h/4h/1d/7d/30d)
   - 返回：多周期 OHLCV + 趋势指标

2. **`POST /api/signals/analyze`**
   - 请求体：`{symbol, period}`
   - 返回：4H+1H 信号 + AI 深度分析（带缓存）

3. **`GET /api/morning-report`**
   - 参数：`date` (可选)
   - 返回：每日早报 JSON

---

### 3. Docker 配置更新

#### `docker-compose.yml`
```yaml
volumes:
  # V7: - ./data:/app/data
  # V2.0: 挂载到宿主机用户目录
  - ~/crypto-signal-data:/app/data
```

**优势**：
- 容器重建时历史数据不丢失
- 便于备份和迁移
- 8GB 自动容量管理

---

## 二、数据库 Schema

### 表结构总览

| 表名 | 主键 | 保留周期 | 用途 |
|------|------|----------|------|
| `klines_30m` | (symbol, open_time) | 30 天 | L1 原子数据 |
| `klines_1d` | (symbol, open_time) | 90 天 | 长期趋势 |
| `ai_cache` | cache_key | 1 小时 | AI 分析缓存 |
| `morning_reports` | report_date | 永久 | 每日早报 |
| `metadata` | key | 永久 | 系统元数据 |

### 索引设计
```sql
CREATE INDEX idx_klines_30m_symbol_time ON klines_30m(symbol, open_time DESC);
CREATE INDEX idx_klines_1d_symbol_time ON klines_1d(symbol, open_time DESC);
CREATE INDEX idx_ai_cache_expires ON ai_cache(expires_at);
```

---

## 三、核心算法

### 1. 冷启动检测
```python
cutoff = now - 24 hours
recent_data = db.query(where open_time > cutoff)
is_cold = len(recent_data) == 0
```

### 2. UPSERT 防重复
```sql
INSERT OR REPLACE INTO klines_30m (...)
VALUES (...)
```

### 3. 30m → 1H 聚合（SQL 窗口函数）
```sql
SELECT 
    (open_time / 3600000) * 3600000 as hour_time,
    FIRST_VALUE(open) OVER w as open,
    MAX(high) OVER w as high,
    MIN(low) OVER w as low,
    LAST_VALUE(close) OVER w as close,
    SUM(volume) OVER w as volume
FROM klines_30m
WINDOW w AS (PARTITION BY symbol, hour_time ORDER BY open_time ASC)
```

### 4. AI 缓存键生成
```
{symbol}:{period}:{MD5(start_end)[:8]}:{YYYYMMDDHH}
Example: BTC/USDT:4h:a3f2e9d1:2024120915
```

### 5. 整理检测
```python
ma_range = abs(ma20 - ma5) / ma10
is_tight = ma_range < 0.02
volume_shrink = volume < volume_ma20 * 0.7
is_consolidating = is_tight and volume_shrink
```

---

## 四、前后对比

### V7 架构（旧）
```
每 2 小时：
  拉取完整 K 线 (4H 120根 + 1H 120根)
    ↓
  计算四维评分
    ↓
  调用 AI（无缓存）
    ↓
  写入 JSON 文件
```

### 2.0 架构（新）
```
每 2 小时：
  采集最近 6 根 30m K 线 → SQLite (UPSERT)
    ↓
  实时聚合 1H / 4H
    ↓
  计算 4H+1H 策略
    ↓
  AI 分析（1 小时缓存）

每日 00:00：
  聚合昨日 1D K 线

每日 00:05：
  生成早报（自动缓存）
```

---

## 五、API 使用示例

### 1. 查询多周期数据
```bash
curl http://localhost:8000/api/signals/periods?symbol=BTC/USDT&period=4h \
  -H "Cookie: session_id=xxx"
```

### 2. 触发 AI 深度分析
```bash
curl -X POST http://localhost:8000/api/signals/analyze \
  -H "Content-Type: application/json" \
  -H "Cookie: session_id=xxx" \
  -d '{"symbol": "BTC/USDT", "period": "4h"}'
```

### 3. 获取每日早报
```bash
curl http://localhost:8000/api/morning-report \
  -H "Cookie: session_id=xxx"
```

---

## 六、待办事项

### 高优先级
- [ ] 安装依赖（`ccxt`, `pandas`, `numpy` 等）
- [ ] 创建宿主机数据目录：`mkdir -p ~/crypto-signal-data`
- [ ] 运行数据库迁移测试
- [ ] 冷启动测试（空数据库 → 历史回补）
- [ ] 验证 UPSERT 防重复机制

### 中优先级
- [ ] 前端适配（多周期 Tab 切换 + AI 按钮）
- [ ] 监控数据库大小（8GB 阈值告警）
- [ ] 增量采集压力测试
- [ ] AI 缓存命中率统计

### 低优先级
- [ ] 性能优化（SQL 查询索引）
- [ ] 添加 Prometheus 监控指标
- [ ] 编写单元测试
- [ ] 文档完善（API 文档）

---

## 七、验证清单

### ✅ 已完成
- [x] 所有新模块语法验证通过
- [x] 修改文件结构正确
- [x] Docker 配置更新
- [x] API 端点添加完成
- [x] 数据库初始化测试通过

### ⏳ 待验证
- [ ] 完整流水线端到端测试
- [ ] 冷启动历史回补
- [ ] 定时任务触发验证
- [ ] AI 缓存有效性
- [ ] 容量清理机制

---

## 八、部署步骤

```bash
# 1. 创建数据目录
mkdir -p ~/crypto-signal-data

# 2. 安装依赖（如果尚未安装）
pip install -r requirements.txt

# 3. 停止旧版本容器
docker-compose down

# 4. 重新构建镜像
docker-compose build

# 5. 启动 2.0 版本
docker-compose up -d

# 6. 查看日志验证
docker-compose logs -f

# 7. 检查数据库初始化
docker exec crypto-signal-backend ls -lh /app/data/crypto_signal.db
```

---

## 九、回滚方案

如果升级出现问题，可以快速回滚到 V7：

```bash
# 1. 停止 2.0 容器
docker-compose down

# 2. 切换到备份分支
git checkout v7-backup-before-2.0-upgrade

# 3. 恢复 docker-compose.yml
git checkout v7-backup-before-2.0-upgrade -- docker-compose.yml

# 4. 重新启动
docker-compose up -d
```

---

## 十、性能预期

### 存储效率
- 30m K线：30 天 × 48 根/天 × 3 币种 ≈ 4320 条记录
- 1d K线：90 天 × 1 根/天 × 3 币种 = 270 条记录
- 预估数据库大小：< 50MB（远低于 8GB 上限）

### 时间成本
- 冷启动回补：~2 分钟（取决于网络速度）
- 增量采集：< 10 秒
- AI 缓存命中：< 100ms
- AI 未命中调用：~3 秒（取决于 DeepSeek API）

### AI 成本节省
- V7：每次刷新都调用 AI（每 2 小时）
- 2.0：同币种同周期 1 小时内复用缓存
- 预期节省：**60-80% AI 调用次数**

---

## 十一、技术亮点

1. **线程安全的数据库连接池**：使用 `threading.local()` 确保每个线程独立连接
2. **WAL 模式**：提升并发读写性能
3. **SQL 窗口函数**：高效实现 K 线聚合
4. **UPSERT 机制**：自动去重 + 自动补漏
5. **缓存键设计**：精确到小时粒度，避免缓存击穿
6. **原子化写入**：保留 V7 的 `.tmp + os.replace` 模式

---

## 十二、联系与支持

- 升级计划文档：`C:\Users\beni3\.claude\plans\adaptive-moseying-hopper.md`
- 测试脚本：`test_imports.py`
- Git 备份分支：`v7-backup-before-2.0-upgrade`

---

**升级完成时间**：2024-12-09  
**版本**：V2.0  
**状态**：核心代码完成，待部署测试
