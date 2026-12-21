"""Derivatives beta service: collect metrics, store snapshots, compute crowding label."""
from typing import Any, Dict, List, Optional

from app.domain.rules import merge_derivatives_config
from app.domain.services.derivative_insights import build_derivative_insights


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


class DerivativeService:
    def __init__(self, provider, repository, config_provider=None):
        self.provider = provider
        self.repository = repository
        self.config_provider = config_provider

    def _config(self) -> Dict[str, Any]:
        cfg = self.config_provider() if self.config_provider else {}
        return merge_derivatives_config(cfg)

    def collect(self, symbol: str, exchange_name: Optional[str] = None) -> Dict[str, Any]:
        cfg = self._config()
        if not cfg.get("enable_derivatives", True):
            return {"symbol": symbol, "available": False, "disabled": True, "errors": ["衍生品数据已关闭"]}

        snapshot = self.provider.fetch(symbol, exchange_name)
        if snapshot.open_interest is not None:
            previous = self.repository.latest_open_interest(symbol, snapshot.exchange)
            if previous and previous > 0:
                snapshot.open_interest_change_pct = round(
                    (snapshot.open_interest - previous) / previous * 100, 4
                )
        try:
            self.repository.save(snapshot)
        except Exception:
            pass

        data = snapshot.to_dict()
        if snapshot.available and cfg.get("divergence_enabled", True):
            snapshot.divergence_warnings = compute_divergence_warnings(snapshot, cfg)
            data["divergence_warnings"] = snapshot.divergence_warnings
        label = "neutral"
        if snapshot.available and cfg.get("crowding_enabled", True):
            funding_pct = snapshot.funding_rate_pct
            oi_change = snapshot.open_interest_change_pct
            high = float(cfg.get("funding_rate_high_pct", 0.05))
            low = float(cfg.get("funding_rate_low_pct", -0.05))
            oi_high = float(cfg.get("oi_change_high_pct", 3.0))
            if funding_pct is not None and funding_pct >= high:
                label = "long_crowded" if (oi_change is None or oi_change >= 0) else "neutral"
            elif funding_pct is not None and funding_pct <= low:
                label = "short_crowded" if (oi_change is None or oi_change >= 0) else "neutral"
            elif oi_change is not None and oi_change >= oi_high and funding_pct is not None:
                if funding_pct > 0:
                    label = "long_crowded"
                elif funding_pct < 0:
                    label = "short_crowded"
        data["crowding_label"] = label if snapshot.available else None
        data["insights"] = (
            build_derivative_insights(data, cfg)
            if snapshot.available
            else {"items": [], "summary": {"tone": "neutral", "text": ""}}
        )
        data["beta"] = True
        return data


def apply_derivatives_to_signal(
    signal: Dict[str, Any], derivatives: Dict[str, Any], config: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Attach derivatives fields and optional symmetric veto/crowding warnings to signal."""
    if not isinstance(signal, dict) or "error" in signal:
        return signal
    signal["derivatives"] = derivatives
    cfg = merge_derivatives_config(config)
    label = derivatives.get("crowding_label") if derivatives.get("available") else None
    direction = signal.get("direction") or signal.get("direction_4h") or {}
    dir_value = direction.get("direction") if isinstance(direction, dict) else None
    warnings = signal.setdefault("warnings", [])
    if label == "short_crowded" and dir_value == "bearish":
        warnings.append("空头拥挤（测试版）：资金费率为负且 OI 上升，逼空风险")
        if cfg.get("derivatives_veto_enabled"):
            signal["derivatives_veto"] = "short_crowded"
            signal["veto_reason"] = "衍生品空头拥挤，禁止做空"
    elif label == "long_crowded" and dir_value == "bullish":
        warnings.append("多头拥挤（测试版）：资金费率为正且 OI 上升，追多风险")
        if cfg.get("derivatives_veto_enabled"):
            signal["derivatives_veto"] = "long_crowded"
            signal["veto_reason"] = "衍生品多头拥挤，禁止做多"
    for warning in derivatives.get("divergence_warnings") or []:
        if warning not in warnings:
            warnings.append(warning)
    return signal
