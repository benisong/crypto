"""本地校验脚本：运行 pytest 与 compileall。"""
import compileall
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
TARGETS = [
    "server.py",
    "news.py",
    "database.py",
    "auth.py",
    "storage.py",
    "netutil.py",
    "json_utils.py",
    "app",
    "pipeline",
    "scripts",
]


def main() -> int:
    result = subprocess.run([sys.executable, "-m", "pytest", "tests/", "-q"], cwd=ROOT)
    if result.returncode != 0:
        return result.returncode
    ok = True
    for target in TARGETS:
        path = ROOT / target
        if not path.exists():
            continue
        if path.is_dir():
            ok = compileall.compile_dir(str(path), quiet=1) and ok
        else:
            ok = compileall.compile_file(str(path), quiet=1) and ok
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
