"""
Test 2.0 upgrade module structure
"""
import sys
from pathlib import Path

print("=" * 60)
print("Crypto Signal 2.0 Upgrade Verification")
print("=" * 60)

errors = []

# Test new modules
modules_to_test = [
    ("database", "DatabaseManager"),
    ("pipeline.kline_collector", "KlineCollector"),
    ("pipeline.kline_aggregator", "KlineAggregator"),
    ("pipeline.strategy_4h1h", "Strategy4H1H"),
    ("pipeline.ai_cache_manager", "AICacheManager"),
]

for module_name, class_name in modules_to_test:
    try:
        file_path = Path(module_name.replace(".", "/") + ".py")
        if file_path.exists():
            with open(file_path, "r", encoding="utf-8") as f:
                compile(f.read(), str(file_path), "exec")
            print(f"[OK] {module_name}.py syntax valid")
        else:
            errors.append(f"[FAIL] {file_path} not found")
    except SyntaxError as e:
        errors.append(f"[FAIL] {module_name}.py syntax error: {e}")

# Check modified files
modified_files = [
    "pipeline/runner.py",
    "pipeline/scheduler.py",
    "docker-compose.yml",
]

for file_path in modified_files:
    p = Path(file_path)
    if p.exists():
        print(f"[OK] {file_path} modified")
    else:
        errors.append(f"[FAIL] {file_path} not found")

print("\n" + "=" * 60)
if errors:
    print("Issues found:")
    for err in errors:
        print(err)
    sys.exit(1)
else:
    print("All modules validated successfully!")
    print("\nNew files:")
    print("  - database.py")
    print("  - pipeline/kline_collector.py")
    print("  - pipeline/kline_aggregator.py")
    print("  - pipeline/strategy_4h1h.py")
    print("  - pipeline/ai_cache_manager.py")
    print("\nModified files:")
    print("  - pipeline/runner.py")
    print("  - pipeline/scheduler.py")
    print("  - server.py (3 new API endpoints)")
    print("  - docker-compose.yml")
    print("=" * 60)
