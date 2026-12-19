"""
零 .env 本地持久化配置中心
"""
import json
import os
import secrets
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, List


DATA_DIR = Path(os.environ.get("CRYPTO_DATA_DIR", Path(__file__).parent / "data"))
CONFIG_FILE = DATA_DIR / "system_config.json"
_config_lock = threading.RLock()


DEFAULT_CONFIG = {
    # 安全与模型配置
    "totp_secret": "",  # 初始为空
    "session_secret": "",  # 首次启动随机生成
    "llm_base_url": "https://api.deepseek.com/v1",
    "llm_api_key": "",
    "llm_model": "deepseek-chat",
    "enable_ai": True,

    # 量化与情报配置
    "symbols": ["BTC/USDT", "ETH/USDT", "SOL/USDT"],
    "atr_sl_multiplier": 1.5,
    "atr_tp_multiplier": 3.0,
    "max_funding_rate_pct": 0.05,
    "custom_rss_feeds": [],
    # 备用行情源（默认空 = 只用 Binance 永续）。本地网络被 Binance 拒绝时可填 ["okx"]
    "market_fallback_exchanges": [],
    # v4.0：引擎切换与 1H 策略/衍生品配置
    "engine_mode": "auto",
    "plan_rules_1h": {},
    "enable_derivatives": True,
    "derivatives_veto_enabled": False,
}


def init_storage():
    """初始化存储目录和配置文件"""
    DATA_DIR.mkdir(exist_ok=True)

    # 设置目录权限为 700
    os.chmod(DATA_DIR, 0o700)

    if not CONFIG_FILE.exists():
        config = DEFAULT_CONFIG.copy()
        # 生成随机 session_secret
        config["session_secret"] = secrets.token_urlsafe(32)
        save_config(config)
        # 设置配置文件权限为 600
        os.chmod(CONFIG_FILE, 0o600)


def load_config() -> Dict[str, Any]:
    """加载配置"""
    with _config_lock:
        if not CONFIG_FILE.exists():
            init_storage()

        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)


def _save_config_unlocked(config: Dict[str, Any]):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(
        prefix=".system_config.", suffix=".tmp", dir=str(DATA_DIR)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(temp_path, 0o600)
        os.replace(temp_path, CONFIG_FILE)
        os.chmod(CONFIG_FILE, 0o600)
    finally:
        if os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
            except OSError:
                pass


def save_config(config: Dict[str, Any]):
    """原子保存配置"""
    with _config_lock:
        _save_config_unlocked(config)


def update_config(updates: Dict[str, Any]) -> Dict[str, Any]:
    """在锁内完成读取-修改-写入，返回更新后的配置"""
    with _config_lock:
        config = load_config()
        config.update(updates)
        _save_config_unlocked(config)
        return dict(config)


def get_config_value(key: str, default: Any = None) -> Any:
    """获取配置项"""
    with _config_lock:
        config = load_config()
        return config.get(key, default)


def set_config_value(key: str, value: Any):
    """设置配置项"""
    update_config({key: value})


def mask_api_key(api_key: str) -> str:
    """脱敏展示 API Key"""
    if not api_key or len(api_key) <= 8:
        return "****"
    return f"{api_key[:4]}{'*' * (len(api_key) - 8)}{api_key[-4:]}"
