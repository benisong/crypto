"""Persistent AI job queue service (single worker, 4H before 1H per version)."""
import asyncio
import json
import threading
import time
from typing import Any, Dict, List, Optional

from app.domain.models import AIJob


class AIQueueService:
    def __init__(self, db, repository, provider, clock, latest_file=None):
        self.db = db
        self.repository = repository
        self.provider = provider
        self.clock = clock
        self.latest_file = latest_file
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._update_lock = threading.Lock()

    def enqueue(self, version: int, jobs: List[tuple]) -> None:
        self.repository.mark_superseded_before(version)
        self.repository.enqueue_jobs(version, jobs)

    def summary(self) -> Dict[str, Any]:
        return self.repository.summary()

    def status_map(self, version: int) -> Dict[str, Dict[str, str]]:
        return self.repository.status_map(version)

    def _load_snapshot(self, version: int) -> Optional[Dict[str, Any]]:
        row = self.db.conn.execute(
            "SELECT result_json FROM signal_snapshots WHERE version = ?", (version,)
        ).fetchone()
        if not row or not row["result_json"]:
            return None
        return json.loads(row["result_json"])

    def _persist_result(self, version: int, mode: str, symbol: str, result: Dict[str, Any], status: str):
        with self._update_lock:
            try:
                from pipeline.runner import file_write_lock
            except Exception:
                file_write_lock = self._update_lock
            with file_write_lock:
                self._persist_result_unlocked(version, mode, symbol, result, status)

    def _persist_result_unlocked(self, version: int, mode: str, symbol: str, result: Dict[str, Any], status: str):
        if True:
            doc = self._load_snapshot(version)
            if doc is not None:
                strategies = doc.setdefault("strategies", {})
                mode_block = strategies.setdefault(mode, {"signals": {}, "ai_analyses": {}, "ai_status": {}})
                if status == "done":
                    mode_block.setdefault("ai_analyses", {})[symbol] = result
                mode_block.setdefault("ai_status", {})[symbol] = status
                if mode == "4h":
                    doc["ai_analyses"] = strategies.get("4h", {}).get("ai_analyses", {})
                try:
                    with self.db.transaction() as conn:
                        conn.execute(
                            "UPDATE signal_snapshots SET result_json = ? WHERE version = ?",
                            (json.dumps(doc, ensure_ascii=False, default=str), version),
                        )
                except Exception:
                    pass
            # update latest file only if same version
            if self.latest_file is not None and self.latest_file.exists():
                try:
                    current = json.loads(self.latest_file.read_text(encoding="utf-8"))
                    if int(current.get("version", -1)) == int(version):
                        strategies = current.setdefault("strategies", {})
                        mode_block = strategies.setdefault(mode, {"signals": {}, "ai_analyses": {}, "ai_status": {}})
                        if status == "done":
                            mode_block.setdefault("ai_analyses", {})[symbol] = result
                        mode_block.setdefault("ai_status", {})[symbol] = status
                        if mode == "4h":
                            current["ai_analyses"] = strategies.get("4h", {}).get("ai_analyses", {})
                        tmp = self.latest_file.with_name(self.latest_file.name + ".ai.tmp")
                        tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
                        import os
                        os.replace(tmp, self.latest_file)
                except Exception:
                    pass

    def process_job(self, job: Dict[str, Any]) -> bool:
        version = int(job["version"])
        mode = job["mode"]
        symbol = job["symbol"]
        job_id = int(job["id"])
        try:
            doc = self._load_snapshot(version)
            if doc is None:
                raise ValueError("signal snapshot not found")
            strategies = doc.get("strategies") or {}
            mode_block = strategies.get(mode) or {}
            signal = (mode_block.get("signals") or {}).get(symbol)
            if signal is None:
                signal = (doc.get("signals") or {}).get(symbol)
            if signal is None or "error" in signal:
                raise ValueError("signal unavailable or error")
            intelligence = doc.get("intelligence") or {}
            fear_greed = doc.get("fear_greed") or {}
            result = asyncio.run(
                self.provider.analyze_symbol(symbol, "1h" if mode == "1h" else "4h", intelligence, fear_greed, signal)
            )
            self.repository.mark_done(job_id, result)
            self._persist_result(version, mode, symbol, result, "done")
            return True
        except Exception as exc:
            self.repository.mark_error(job_id, str(exc))
            self._persist_result(version, mode, symbol, {}, "error")
            return False

    def run_pending(self) -> int:
        processed = 0
        while True:
            job = self.repository.claim_next()
            if not job:
                break
            self.process_job(job)
            processed += 1
        return processed

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self.repository.reset_unfinished_on_startup()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="ai-queue-worker", daemon=True)
        self._thread.start()

    def _loop(self):
        while not self._stop.is_set():
            try:
                processed = self.run_pending()
            except Exception:
                processed = 0
            if processed == 0:
                self._stop.wait(1.0)

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
            self._thread = None
