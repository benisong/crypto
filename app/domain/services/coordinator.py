"""Thread-safe pipeline/maintenance coordinator with state and waiting support."""
import threading
import time
import uuid
from typing import Dict, Optional, Tuple


class PipelineCoordinator:
    def __init__(self):
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self.state: Dict[str, object] = {
            "is_running": False,
            "current_step": "",
            "last_error": None,
            "owner": None,
        }
        self._maintenance = False

    def try_start(self, reason: str = "manual") -> Tuple[bool, str, Optional[str]]:
        with self._lock:
            if self.state["is_running"]:
                return False, "流水线正在运行中", None
            if self._maintenance:
                return False, "数据库维护任务正在运行中", None
            owner = uuid.uuid4().hex
            self.state.update(
                {
                    "is_running": True,
                    "current_step": "0/7 准备中",
                    "last_error": None,
                    "owner": owner,
                }
            )
            return True, "", owner

    def finish(self, owner: Optional[str] = None):
        with self._cond:
            if owner is None or self.state.get("owner") == owner:
                self.state["is_running"] = False
                self.state["owner"] = None
                self._cond.notify_all()

    def set_error(self, error: str, owner: Optional[str] = None):
        with self._lock:
            if owner is None or self.state.get("owner") == owner:
                self.state["last_error"] = error

    def set_step(self, step: str):
        with self._lock:
            self.state["current_step"] = step

    def try_acquire_maintenance(self) -> bool:
        with self._lock:
            if self.state["is_running"] or self._maintenance:
                return False
            self._maintenance = True
            return True

    def release_maintenance(self):
        with self._cond:
            self._maintenance = False
            self._cond.notify_all()

    def is_running(self) -> bool:
        with self._lock:
            return bool(self.state["is_running"])

    def is_maintenance(self) -> bool:
        with self._lock:
            return self._maintenance

    def wait_until_idle(self, timeout: float = 180.0) -> bool:
        deadline = time.time() + timeout
        with self._cond:
            while self.state["is_running"] or self._maintenance:
                remaining = deadline - time.time()
                if remaining <= 0:
                    return False
                self._cond.wait(timeout=remaining)
            return True
