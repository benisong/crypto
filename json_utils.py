"""JSON 安全清洗：NaN/Infinity 转为 None，保证严格 JSON。"""
import math


def sanitize_json(value):
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: sanitize_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize_json(item) for item in value]
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):
        try:
            return sanitize_json(value.item())
        except Exception:
            return value
    return value
