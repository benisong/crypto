"""ccxt derivatives adapter (funding rate / open interest / optional long-short ratio)."""
from typing import Optional

from app.domain.models import DerivativeSnapshot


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


class CcxtDerivativeProvider:
    """Fetch public derivatives metrics with candidate exchange fallback (single attempt each)."""

    def __init__(self, gateway=None, candidates_fn=None, clock=None):
        if gateway is None:
            from pipeline import exchanges as legacy_exchanges
            gateway = type(
                "Gateway",
                (),
                {
                    "candidates": staticmethod(legacy_exchanges.exchange_candidates),
                    "make_exchange": staticmethod(legacy_exchanges.make_exchange),
                    "resolve_symbol": staticmethod(legacy_exchanges.resolve_derivative_symbol),
                },
            )()
        self.gateway = gateway
        self.candidates_fn = candidates_fn or gateway.candidates
        self.clock = clock

    def fetch(self, symbol: str, exchange_name: Optional[str] = None) -> DerivativeSnapshot:
        from datetime import datetime, timezone

        now = (
            datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            if self.clock is None
            else self.clock.now_iso()
        )
        candidates = list(self.candidates_fn() or ["binance"])
        if exchange_name and exchange_name in candidates:
            candidates.remove(exchange_name)
            candidates.insert(0, exchange_name)

        errors = []
        for name in candidates:
            try:
                exchange = self.gateway.make_exchange(name, timeout=5000)
                exchange.load_markets()
                resolved = self.gateway.resolve_symbol(exchange, symbol)
            except Exception as exc:
                errors.append(f"{name}: init failed: {str(exc)[:120]}")
                continue

            snap = DerivativeSnapshot(symbol=symbol, exchange=name, ts=now, errors=[])
            got = False
            try:
                info = exchange.fetch_funding_rate(resolved)
                rate = (info or {}).get("fundingRate")
                if rate is not None:
                    snap.funding_rate = float(rate)
                    snap.funding_rate_pct = round(float(rate) * 100, 5)
                    got = True
            except Exception as exc:
                snap.errors.append(f"funding: {str(exc)[:100]}")

            try:
                oi = exchange.fetch_open_interest(resolved)
                oi_value = _open_interest_value(oi)
                if oi_value is not None:
                    snap.open_interest = oi_value
                    got = True
            except Exception as exc:
                snap.errors.append(f"oi: {str(exc)[:100]}")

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

            # Optional long/short ratio: only if ccxt exposes it
            fetch_lsr = getattr(exchange, "fetch_long_short_ratio", None)
            if callable(fetch_lsr):
                try:
                    lsr = fetch_lsr(resolved)
                    value = None
                    if isinstance(lsr, dict):
                        value = lsr.get("longShortRatio") or lsr.get("ratio")
                    if value is not None:
                        snap.long_short_ratio = float(value)
                        got = True
                except Exception as exc:
                    snap.errors.append(f"long_short_ratio: {str(exc)[:100]}")

            snap.available = got
            if got:
                return snap
            errors.append(f"{name}: " + "; ".join(snap.errors or ["no data"]))

        return DerivativeSnapshot(
            symbol=symbol,
            ts=now,
            available=False,
            errors=errors or ["无可用交易所"],
        )
