# 衍生品与现货对比辅助设计（24h 窗口）

日期：2026-12-20

## 目标与边界

在现有衍生品数据采集基础上，同一交易所内补充现货价格、成交量和 24h 变化，用于：

1. 在信号卡片展示辅助参考信息；
2. 在出现明显价量仓背离或极端基差时追加警告文案。

严格边界：

- 仅作为辅助信息，不计入评分、不改变策略方向、不参与仓位计算。
- 不新增否决条件；现有 `derivatives_veto_enabled` 拥挤否决逻辑保持不变。
- 只做同一交易所内对比，不比较跨平台绝对成交量。

## 数据采集

`CcxtDerivativeProvider.fetch` 在完成资金费率和 OI 采集后，在同一交易所实例上继续采集，每项独立 `try/except`：

- 现货 ticker：`fetch_ticker(symbol)`，提取 `last`、`percentage`、`quoteVolume`
- 永续 ticker：`fetch_ticker(resolved)`，提取 `last`、`percentage`、`quoteVolume`
- 永续 24h OI 变化：`fetch_open_interest_history(resolved, "1h", 25)`，用最早与最新 OI 计算变化率

新增字段（加入 `DerivativeSnapshot`，通过 `to_dict()` 输出到信号）：

- `spot_price`
- `perp_price`
- `basis_pct` = `(perp_price - spot_price) / spot_price * 100`，保留 4 位小数
- `spot_change_24h_pct`
- `perp_change_24h_pct`
- `spot_quote_volume_24h`
- `perp_quote_volume_24h`
- `volume_ratio` = `perp_quote_volume_24h / spot_quote_volume_24h`，保留 4 位小数
- `open_interest_change_24h_pct`

约束：

- 不修改 `derivative_snapshots` 表结构，新增对比字段不落库。
- 新增请求任一失败只追加到 `snapshot.errors`，不影响已有 `available` 判定。
- 若 `fetch_open_interest_history` 不受支持，`open_interest_change_24h_pct` 为 `null`，不触发依赖它的警告。

## 背离警告

`DerivativeService.collect` 在现有 `crowding_label` 逻辑后计算 `divergence_warnings: List[str]`，仅在 `snapshot.available` 且 `cfg["divergence_enabled"]` 为真时计算。阈值加入 `DEFAULT_DERIVATIVES_CONFIG`：

| 配置键 | 默认值 | 说明 |
| --- | --- | --- |
| `divergence_enabled` | `true` | 是否计算背离警告 |
| `basis_extreme_pct` | `0.5` | 基差绝对值阈值（%） |
| `price_change_high_pct` | `3.0` | 24h 价格变化阈值（%） |
| `oi_change_24h_high_pct` | `10.0` | 24h OI 变化阈值（%） |
| `volume_ratio_high` | `5.0` | 永续/现货 24h 成交额比阈值 |

触发规则（可同时命中多条）：

1. 基差极端：`|basis_pct| >= basis_extreme_pct`
   - 文案：永续溢价（基差为正）或永续贴水（基差为负）极端
2. 杠杆推动：`perp_change_24h_pct >= price_change_high_pct` 且 `open_interest_change_24h_pct >= oi_change_24h_high_pct` 且 `volume_ratio >= volume_ratio_high`
   - 文案：杠杆推动上涨，现货量能未同步放大，谨慎追多
3. 空头回补：`perp_change_24h_pct >= price_change_high_pct` 且 `open_interest_change_24h_pct <= -oi_change_24h_high_pct`
   - 文案：空头回补上涨，OI 下降，趋势持续性存疑
4. 新增空头：`perp_change_24h_pct <= -price_change_high_pct` 且 `open_interest_change_24h_pct >= oi_change_24h_high_pct`
   - 文案：下跌伴随 OI 上升，新增空头，注意逼空
5. 多头去杠杆：`perp_change_24h_pct <= -price_change_high_pct` 且 `open_interest_change_24h_pct <= -oi_change_24h_high_pct`
   - 文案：下跌伴随 OI 下降，多头去杠杆

缺少所需字段（`None`）的规则直接跳过。

## 信号与展示

- `apply_derivatives_to_signal` 将 `divergence_warnings` 追加到信号 `warnings`，与现有方向无关，不设置否决字段。
- 新闻页信号卡片在现有衍生品行下方增加一行辅助信息：基差、永续/现货量比、24h OI 变化；字段为空时显示 `—`。
- 警告通过现有 `s.warnings` 渲染区域展示。

## 测试与验证

- 适配器：同一交易所内正确计算基差、量比、24h 变化；部分接口失败不影响 `available`。
- 服务：5 类警告分支、字段缺失不触发、`divergence_enabled=false` 不触发、阈值可配置。
- 信号：背离警告进入 `warnings` 且不产生否决。
- API/快速刷新链路：信号文档包含新增展示字段。
- 运行 `python -m pytest -q` 全部通过。
