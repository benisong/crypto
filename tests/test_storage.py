import json

import storage


def test_save_config_atomic_failure_keeps_original(monkeypatch):
    original = storage.load_config()
    monkeypatch.setattr(storage.os, "replace", lambda *a, **k: (_ for _ in ()).throw(OSError("boom")))

    try:
        storage.save_config({**original, "llm_model": "should-not-save"})
    except OSError:
        pass

    assert storage.load_config() == original
    leftovers = list(storage.DATA_DIR.glob(".system_config.*.tmp"))
    assert leftovers == []


def test_update_config_merges_fields():
    before = storage.load_config()
    updated = storage.update_config({"llm_model": "updated-model", "enable_ai": False})
    assert updated["llm_model"] == "updated-model"
    assert updated["enable_ai"] is False
    assert storage.load_config()["llm_model"] == "updated-model"
    assert updated["symbols"] == before["symbols"]
    # 恢复，避免影响同进程后续测试
    storage.update_config({"llm_model": before.get("llm_model"), "enable_ai": before.get("enable_ai", True)})
