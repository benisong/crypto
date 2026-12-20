"""Domain models for v4.0 (pure dataclasses, no infrastructure dependencies)."""
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class DerivativeSnapshot:
    symbol: str
    exchange: Optional[str] = None
    ts: str = ""
    funding_rate: Optional[float] = None
    funding_rate_pct: Optional[float] = None
    open_interest: Optional[float] = None
    open_interest_change_pct: Optional[float] = None
    long_short_ratio: Optional[float] = None
    long_short_ratio_change_pct: Optional[float] = None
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
    available: bool = False
    errors: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class AIJob:
    version: int
    mode: str
    symbol: str
    status: str = "pending"
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class BacktestScenario:
    outcome: str
    exit_price: Optional[float] = None
    r_multiple: Optional[float] = None
    mae_pct: Optional[float] = None


@dataclass
class BacktestResult:
    plan_id: int
    symbol: str
    strategy_mode: str
    direction: str
    entry_type: str
    status: str  # filled / unfilled / sl / tp1 / open / uncertain / data_not_ready
    filled: bool = False
    fill_elapsed_minutes: Optional[float] = None
    entry_price: Optional[float] = None
    exit_price: Optional[float] = None
    exit_elapsed_minutes: Optional[float] = None
    mae_pct: Optional[float] = None
    mae_amount: Optional[float] = None
    mae_r: Optional[float] = None
    r_multiple: Optional[float] = None
    scenarios: List[BacktestScenario] = field(default_factory=list)
    message: str = ""
    cached: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
