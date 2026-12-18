def test_core_modules_importable():
    import auth  # noqa: F401
    import database  # noqa: F401
    import news  # noqa: F401
    import server  # noqa: F401
    import storage  # noqa: F401
    from pipeline import (  # noqa: F401
        ai_analyst,
        ai_cache_manager,
        collectors,
        kline_aggregator,
        kline_collector,
        math_engine,
        position_planner,
        runner,
        scheduler,
        strategy_4h1h,
        trade_ledger,
    )
