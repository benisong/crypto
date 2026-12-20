# 衍生品与现货对比辅助 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在同一交易所内补充现货价格/成交量和 24h 变化，作为信号卡片的辅助展示，并在明显价量仓背离或极端基差时追加警告文案。

**Architecture:** 扩展 `CcxtDerivativeProvider` 采集同交易所现货与永续 ticker 及 24h OI 历史，结果放入 `DerivativeSnapshot`（不落库）；`DerivativeService` 根据可配置阈值生成 `divergence_warnings`；`apply_derivatives_to_signal` 将其追加到信号 `warnings`；前端卡片展示新增辅助字段。

**Tech Stack:** Python 3.11, ccxt, pytest, FastAPI, vanilla JS.

---

### Task 1: 扩展 DerivativeSnapshot 字段并实现采集辅助字段

**Files:**
- Modify: `app/domain/models/__init__.py:7-22`
- Modify: `app/adapters/derivatives.py`
- Test: `tests/test_exchanges.py:57-91`

- [ ] **Step 1: 更新适配器测试为完整 24h 对比场景**

将 `tests/test_exchanges.py` 中 `test_derivative_provider_fetches_contract_symbol` 的 `FakeExchange` 改为：

```python
    class FakeExchange:
        markets = {
            "BTC/USDT": {"base": "BTC", "quote": "USDT", "spot": True},
            "BTC/USDT:USDT": {
                "base": "BTC", "quote": "USDT", "swap": True, "contract": True,
            },
        }

        def load_markets(self):
            pass

        def fetch_funding_rate(self, symbol):
            seen.append(("funding", symbol))
            if ":" not in symbol:
                raise RuntimeError("supports linear and inverse contracts only")
            return {"fundingRate": 0.0001}

        def fetch_open_interest(self, symbol):
            seen.append(("oi", symbol))
            return {"openInterestAmount": 123.0, "openInterestValue": 456789.0}

        def fetch_ticker(self, symbol):
            seen.append(("ticker", symbol))
            if ":" in symbol:
                return {"last": 101.0, "percentage": 4.5, "quoteVolume": 3000.0}
            return {"last": 100.0, "percentage": 4.0, "quoteVolume": 1000.0}

        def fetch_open_interest_history(self, symbol, timeframe="1h", limit=25):
            seen.append(("oi_history", symbol))
            return [
                {"openInterestAmount": 100.0},
                {"openInterestAmount": 112.0},
            ]
```

并在同一测试末尾追加断言：

```python
    assert snap.spot_price == 100.0
    assert snap.perp_price == 101.0
    assert snap.basis_pct == pytest.approx(1.0)
    assert snap.spot_change_24h_pct == 4.0
    assert snap.perp_change_24h_pct == 4.5
    assert snap.volume_ratio == pytest.approx(3.0)
    assert snap.open_interest_change_24h_pct == pytest.approx(12.0)
    assert ("ticker", "BTC/USDT") in seen
    assert ("ticker", "BTC/USDT:USDT") in seen
    assert ("oi_history", "BTC/USDT:USDT") in seen
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_exchanges.py::test_derivative_provider_fetches_contract_symbol -q`
Expected: FAIL，`fetch_ticker` 未调用、新增字段不存在。

- [ ] **Step 3: 在 DerivativeSnapshot 增加字段**

在 `app/domain/models/__init__.py` 的 `DerivativeSnapshot` 中 `long_short_ratio_change_pct` 后加入：

```python
    spot_price: Optional[float] = None
    perp_price: Optional[float] = None
    basis_pct: Optional[float] = None
    spot_change_24h_pct: Optional[float] = None
    perp_change_24h_pct: Optional[float] = None
    spot_quote_volume_24h: Optional[float] = None
    perp_quote_volume_24h: Optional[float] = None
    volume_ratio: Optional[float] = None
    open_interest_change_24h_pct: Optional[float] = None
    divergence_warnings: List[str] = field(default_factory=list)
```

- [ ] **Step 4: 实现适配器辅助字段采集**

在 `app/adapters/derivatives.py` 顶部加入辅助函数：

```python
def _open_interest_value(data) -> Optional[float]:
    if not isinstance(data, dict):
        return None
    for key in ("openInterest", "openInterestAmount", "openInterestValue"):
        value = data.get(key)
        if value is not None:
            try:
                return float(value)
            except (TypeError, ValueError):
                return None
    return None
```

将现有 OI 解析替换为：

```python
            try:
                oi = exchange.fetch_open_interest(resolved)
                oi_value = _open_interest_value(oi)
                if oi_value is not None:
                    snap.open_interest = oi_value
                    got = True
            except Exception as exc:
                snap.errors.append(f"oi: {str(exc)[:100]}")
```

在 OI 块之后、long/short ratio 块之前插入：

```python
            try:
                spot_ticker = exchange.fetch_ticker(symbol) or {}
                spot_price = spot_ticker.get("last")
                if spot_price is not None:
                    snap.spot_price = float(spot_price)
                    pct = spot_ticker.get("percentage")
                    if pct is not None:
                        snap.spot_change_24h_pct = float(pct)
                    vol = spot_ticker.get("quoteVolume")
                    if vol is not None:
                        snap.spot_quote_volume_24h = float(vol)
            except Exception as exc:
                snap.errors.append(f"spot_ticker: {str(exc)[:100]}")

            try:
                perp_ticker = exchange.fetch_ticker(resolved) or {}
                perp_price = perp_ticker.get("last")
                if perp_price is not None:
                    snap.perp_price = float(perp_price)
                    pct = perp_ticker.get("percentage")
                    if pct is not None:
                        snap.perp_change_24h_pct = float(pct)
                    vol = perp_ticker.get("quoteVolume")
                    if vol is not None:
                        snap.perp_quote_volume_24h = float(vol)
            except Exception as exc:
                snap.errors.append(f"perp_ticker: {str(exc)[:100]}")

            if snap.spot_price and snap.perp_price:
                snap.basis_pct = round(
                    (snap.perp_price - snap.spot_price) / snap.spot_price * 100, 4
                )
            if (
                snap.spot_quote_volume_24h
                and snap.spot_quote_volume_24h > 0
                and snap.perp_quote_volume_24h is not None
            ):
                snap.volume_ratio = round(
                    snap.perp_quote_volume_24h / snap.spot_quote_volume_24h, 4
                )

            try:
                history = exchange.fetch_open_interest_history(resolved, "1h", 25)
                values = [_open_interest_value(p) for p in (history or [])]
                values = [v for v in values if v is not None]
                if len(values) >= 2 and values[0] > 0:
                    snap.open_interest_change_24h_pct = round(
                        (values[-1] - values[0]) / values[0] * 100, 4
                    )
            except Exception as exc:
                snap.errors.append(f"oi_history: {str(exc)[:100]}")
```

- [ ] **Step 5: 运行测试确认通过**

Run: `python -m pytest tests/test_exchanges.py -q`
Expected: 7 passed。

- [ ] **Step 6: 提交**

```bash
git add app/domain/models/__init__.py app/adapters/derivatives.py tests/test_exchanges.py
git commit -m "feat(derivatives): 采集现货与永续24h对比数据"
```

### Task 2: 配置阈值并生成背离警告

**Files:**
- Modify: `app/domain/rules.py:26-33`
- Modify: `app/domain/services/derivatives_service.py`
- Test: `tests/test_v4_domain.py:51-83`

- [ ] **Step 1: 编写失败测试**

在 `tests/test_v4_domain.py` 的 `test_derivative_service_partial_and_crowding` 之后新增：

```python
def test_derivative_divergence_warnings_and_disable():
    class Repo:
        def latest_open_interest(self, symbol, exchange=None):
            return None

        def save(self, snap):
            pass

    class Provider:
        def __init__(self, snap):
            self.snap = snap

        def fetch(self, symbol, exchange_name=None):
            return self.snap

    def run(snap, cfg=None):
        svc = DerivativeService(Provider(snap), Repo(), config_provider=lambda: cfg or {})
        return svc.collect("BTC/USDT", "binance")

    base = dict(
        symbol="BTC/USDT", exchange="binance", ts="2026-01-01T00:00:00Z",
        available=True, funding_rate=0.0001, funding_rate_pct=0.01,
        open_interest=100.0,
    )

    leverage = run(DerivativeSnapshot(
        **base, perp_change_24h_pct=5.0, open_interest_change_24h_pct=12.0,
        volume_ratio=6.0, basis_pct=0.1,
    ))
    assert any("杠杆推动上涨" in w for w in leverage["divergence_warnings"])

    short_cover = run(DerivativeSnapshot(
        **base, perp_change_24h_pct=5.0, open_interest_change_24h_pct=-12.0,
    ))
    assert any("空头回补" in w for w in short_cover["divergence_warnings"])

    new_short = run(DerivativeSnapshot(
        **base, perp_change_24h_pct=-5.0, open_interest_change_24h_pct=12.0,
    ))
    assert any("新增空头" in w for w in new_short["divergence_warnings"])

    unwind = run(DerivativeSnapshot(
        **base, perp_change_24h_pct=-5.0, open_interest_change_24h_pct=-12.0,
    ))
    assert any("多头去杠杆" in w for w in unwind["divergence_warnings"])

    basis = run(DerivativeSnapshot(**base, basis_pct=0.8))
    assert any("永续溢价极端" in w for w in basis["divergence_warnings"])

    disabled = run(DerivativeSnapshot(**base, basis_pct=0.8), {"divergence_enabled": False})
    assert disabled["divergence_warnings"] == []

    missing = run(DerivativeSnapshot(**base, perp_change_24h_pct=5.0))
    assert missing["divergence_warnings"] == []
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_v4_domain.py::test_derivative_divergence_warnings_and_disable -q`
Expected: FAIL，`divergence_warnings` 不存在。

- [ ] **Step 3: 增加默认配置**

在 `app/domain/rules.py` 的 `DEFAULT_DERIVATIVES_CONFIG` 中加入：

```python
    "divergence_enabled": True,
    "basis_extreme_pct": 0.5,
    "price_change_high_pct": 3.0,
    "oi_change_24h_high_pct": 10.0,
    "volume_ratio_high": 5.0,
```

- [ ] **Step 4: 实现警告计算并接入 collect**

在 `app/domain/services/derivatives_service.py` 头部加入 `List` 导入并新增函数：

```python
def compute_divergence_warnings(snapshot, cfg: Dict[str, Any]) -> List[str]:
    warnings: List[str] = []
    basis = snapshot.basis_pct
    price = snapshot.perp_change_24h_pct
    oi = snapshot.open_interest_change_24h_pct
    ratio = snapshot.volume_ratio

    basis_extreme = float(cfg.get("basis_extreme_pct", 0.5))
    price_high = float(cfg.get("price_change_high_pct", 3.0))
    oi_high = float(cfg.get("oi_change_24h_high_pct", 10.0))
    ratio_high = float(cfg.get("volume_ratio_high", 5.0))

    if basis is not None and abs(basis) >= basis_extreme:
        if basis > 0:
            warnings.append(f"永续溢价极端（基差 {basis:.2f}%）：谨慎追多")
        else:
            warnings.append(f"永续贴水极端（基差 {basis:.2f}%）：谨慎追空")
    if price is not None and oi is not None:
        if price >= price_high and oi >= oi_high and ratio is not None and ratio >= ratio_high:
            warnings.append("杠杆推动上涨：现货量能未同步放大，谨慎追多")
        if price >= price_high and oi <= -oi_high:
            warnings.append("空头回补上涨：OI 下降，趋势持续性存疑")
        if price <= -price_high and oi >= oi_high:
            warnings.append("下跌伴随 OI 上升：新增空头，注意逼空")
        if price <= -price_high and oi <= -oi_high:
            warnings.append("下跌伴随 OI 下降：多头去杠杆")
    return warnings
```

在 `DerivativeService.collect` 中 `data = snapshot.to_dict()` 之前加入：

```python
        if snapshot.available and cfg.get("divergence_enabled", True):
            snapshot.divergence_warnings = compute_divergence_warnings(snapshot, cfg)
```

- [ ] **Step 5: 运行测试确认通过**

Run: `python -m pytest tests/test_v4_domain.py -q`
Expected: 全部通过。

- [ ] **Step 6: 提交**

```bash
git add app/domain/rules.py app/domain/services/derivatives_service.py tests/test_v4_domain.py
git commit -m "feat(derivatives): 增加价量仓背离警告"
```

### Task 3: 警告写入信号并展示辅助字段

**Files:**
- Modify: `app/domain/services/derivatives_service.py:56-78`
- Modify: `app/interfaces/web/news/static/news.js:40-42`
- Test: `tests/test_v4_domain.py`
- Test: `tests/test_v4_api.py:62-78`

- [ ] **Step 1: 编写信号警告失败测试**

在 `tests/test_v4_domain.py` 末尾新增：

```python
def test_apply_derivatives_appends_divergence_warnings_without_veto():
    from app.domain.services.derivatives_service import apply_derivatives_to_signal

    sig = {"direction": {"direction": "bullish"}}
    data = {
        "available": True,
        "crowding_label": "neutral",
        "divergence_warnings": ["杠杆推动上涨：现货量能未同步放大，谨慎追多"],
    }
    out = apply_derivatives_to_signal(sig, data, {"derivatives_veto_enabled": True})
    assert out["derivatives"] is data
    assert "杠杆推动上涨：现货量能未同步放大，谨慎追多" in out["warnings"]
    assert "derivatives_veto" not in out
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_v4_domain.py::test_apply_derivatives_appends_divergence_warnings_without_veto -q`
Expected: FAIL，`warnings` 为空。

- [ ] **Step 3: 追加警告到信号**

在 `apply_derivatives_to_signal` 中现有 crowding 分支之后、`return signal` 之前加入：

```python
    for warning in derivatives.get("divergence_warnings") or []:
        if warning not in warnings:
            warnings.append(warning)
```

- [ ] **Step 4: 前端展示辅助行**

在 `app/interfaces/web/news/static/news.js` 第 41 行衍生品展示后新增一行：

```javascript
    if(dv&&dv.available&&(dv.basis_pct!=null||dv.volume_ratio!=null||dv.open_interest_change_24h_pct!=null)){html+='<div class="msg">辅助：基差 '+fmtN(dv.basis_pct,3)+'% · 永续/现货量比 '+fmtN(dv.volume_ratio,2)+' · 24h OI 变化 '+fmtN(dv.open_interest_change_24h_pct,2)+'%</div>';}
```

- [ ] **Step 5: 更新快速刷新链路断言**

在 `tests/test_v4_api.py` 的 `FakeDerivativeService.collect` 返回字典中加入：

```python
            "basis_pct": 0.12,
            "volume_ratio": 2.5,
            "open_interest_change_24h_pct": 6.0,
            "divergence_warnings": ["杠杆推动上涨：现货量能未同步放大，谨慎追多"],
```

并在 `test_v4_quick_compute_save_trade_and_backtest` 中追加断言：

```python
        assert sig_1h["derivatives"]["basis_pct"] == 0.12
        assert "杠杆推动上涨：现货量能未同步放大，谨慎追多" in sig_1h["warnings"]
```

- [ ] **Step 6: 运行全部测试**

Run: `python -m pytest -q`
Expected: 全部通过。

- [ ] **Step 7: 提交并推送**

```bash
git add app/domain/services/derivatives_service.py app/interfaces/web/news/static/news.js tests/test_v4_domain.py tests/test_v4_api.py
git commit -m "feat(derivatives): 信号卡片展示现货对比并追加背离警告"
git push origin main
```
