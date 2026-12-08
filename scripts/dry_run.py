"""
真实干跑：完整执行一次流水线（访问 Binance / RSS / Alternative.me）
用法：python scripts/dry_run.py
"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.collectors import run_collection  # noqa: E402
from pipeline.math_engine import generate_signal  # noqa: E402
from pipeline.runner import atomic_write_json, LATEST_SIGNAL_FILE, get_next_version  # noqa: E402
from storage import get_config_value  # noqa: E402


async def main():
    print("== 步骤 1/3：采集盘面与四维情报 ==")
    collection = await run_collection()

    ok = [s for s, d in collection["market_data"].items() if d["success"]]
    failed = [s for s, d in collection["market_data"].items() if not d["success"]]
    print(f"   盘面成功：{ok}")
    if failed:
        print(f"   盘面失败：{failed}")

    intel = collection["intelligence"]
    for channel, items in intel.items():
        print(f"   情报[{channel}]：{len(items)} 条")

    fg = collection["fear_greed_index"]
    print(f"   恐慌贪婪指数：{fg.get('today')}")

    print("== 步骤 2/3：四维量化评分 ==")
    signals = {}
    for symbol, market_data in collection["market_data"].items():
        market_data["collected_at"] = collection["collected_at"]
        sig = generate_signal(
            symbol,
            market_data,
            float(get_config_value("atr_sl_multiplier", 1.5)),
            float(get_config_value("atr_tp_multiplier", 3.0)),
            float(get_config_value("max_funding_rate_pct", 0.05)),
        )
        signals[symbol] = sig
        if "error" in sig:
            print(f"   {symbol}: 失败 - {sig['error']}")
        else:
            print(f"   {symbol}: {sig['status']} | 评分 {sig['total_score']} | "
                  f"价格 {sig['current_price']} | 仓位 {sig['risk_levels']['position_size']}")

    print("== 步骤 3/3：AI 投研简报 ==")
    from pipeline.ai_analyst import generate_briefing

    briefing = await generate_briefing(intel, fg, signals)
    if briefing.get("error"):
        print(f"   AI 降级：{briefing['error']}")
    else:
        print(f"   AI 简报：{briefing.get('macro_and_fed', '')[:60]}...")

    result = {
        "version": get_next_version(),
        "generated_at": collection["collected_at"],
        "signals": signals,
        "briefing": briefing,
        "intelligence": intel,
        "fear_greed": fg,
    }
    atomic_write_json(LATEST_SIGNAL_FILE, result)
    print(f"\n已写入 {LATEST_SIGNAL_FILE}（version={result['version']}）")
    print(json.dumps({"version": result["version"],
                      "statuses": {k: v.get("status") for k, v in signals.items()}},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
