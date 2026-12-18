"""
真实干跑（隔离模式）：使用临时数据目录执行 V2 采集与策略，不触碰生产数据。
用法：python scripts/dry_run.py
"""
import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _prepare_config(tmp_dir: Path):
    prod_config = ROOT / "data" / "system_config.json"
    if prod_config.exists():
        shutil.copyfile(prod_config, tmp_dir / "system_config.json")


async def _run():
    from database import DatabaseManager
    from pipeline.kline_collector import KlineCollector
    from pipeline.kline_aggregator import KlineAggregator
    from pipeline.strategy_4h1h import Strategy4H1H
    from pipeline.collectors import collect_intelligence, fetch_fear_greed_index
    from storage import DATA_DIR, get_config_value

    db_path = DATA_DIR / "crypto_signal.db"
    db = DatabaseManager(db_path)
    try:
        print("== 步骤 1/3：采集 30m K 线（临时数据库） ==")
        collector = KlineCollector(db)
        collection_result = await collector.collect_all_symbols()
        print(f"   成功 {collection_result['success_count']} / 失败 {collection_result['failure_count']}")

        print("== 步骤 2/3：V2 策略计算 ==")
        aggregator = KlineAggregator(db)
        strategy = Strategy4H1H(aggregator)
        atr_sl = float(get_config_value("atr_sl_multiplier", 1.5))
        atr_tp = float(get_config_value("atr_tp_multiplier", 3.0))
        symbols = get_config_value("symbols", ["BTC/USDT", "ETH/USDT", "SOL/USDT"])
        for symbol in symbols:
            info = (collection_result.get("results") or {}).get(symbol) or {}
            if not info.get("success"):
                print(f"   {symbol}: 采集失败 - {info.get('error', '')}")
                continue
            signal = strategy.generate_signal(symbol, atr_sl, atr_tp)
            if "error" in signal:
                print(f"   {symbol}: {signal['error']}")
            else:
                print(
                    f"   {symbol}: 4H {signal['direction_4h']['direction']} | "
                    f"ADX {signal['direction_4h'].get('adx')} | "
                    f"等待回踩 {signal['wait_for_pullback']}"
                )

        print("== 步骤 3/3：情报采集（不调用 AI） ==")
        intelligence = await collect_intelligence()
        fear_greed = await fetch_fear_greed_index()
        for channel, items in intelligence.items():
            print(f"   情报[{channel}]：{len(items)} 条")
        print(f"   恐慌贪婪指数：{fear_greed.get('today')}")
        print(f"\n临时目录：{DATA_DIR}")
    finally:
        db.close()


def main():
    with tempfile.TemporaryDirectory(prefix="crypto-dry-run-") as tmp:
        tmp_dir = Path(tmp)
        _prepare_config(tmp_dir)
        os.environ["CRYPTO_DATA_DIR"] = str(tmp_dir)
        asyncio.run(_run())


if __name__ == "__main__":
    main()
