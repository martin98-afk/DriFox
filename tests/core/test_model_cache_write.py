"""启动期间写入模型目录时，已有内容仍可供选模和计价使用。"""

import json
import math

from plugins.conversation_engine.core.modelmeta import models_dev_sync as sync


def test_cache_published_only_after_encoding(tmp_path):
    path = tmp_path / "models.json"
    previous = {"provider_models": {"原始": ["模型"]}}
    sync._save_cache(previous, path)
    sync._save_cache({"provider_models": {"新": [object()]}}, path)
    assert sync._load_cache(path) == previous
    assert list(tmp_path.iterdir()) == [path]


def test_catalog_write_retains_legacy_numeric_values_and_unicode(tmp_path):
    path = tmp_path / "models.json"
    sync._save_cache({"description": "中文🦊\ud800", "prices": [0.0, float("inf"), float("nan")]}, path)
    loaded = sync._load_cache(path)
    assert loaded is not None
    assert loaded["description"] == "中文🦊\ud800"
    assert loaded["prices"][:2] == [0.0, float("inf")]
    assert math.isnan(loaded["prices"][2])


def test_catalog_chunk_boundaries_match_original_bytes(tmp_path):
    path = tmp_path / "models.json"
    models = {f'模型🦊"{i}': {"cost": i / 3, "label": "中文\ud800"} for i in range(257)}
    data = {
        "_schema_version": 1,
        "empty": {},
        "model_capabilities": models,
        "model_capabilities_partitioned": {"a": {}, 'b"': models, "c": dict(list(models.items())[:128])},
        "provider_models": {"b": list(models)},
    }
    sync._save_cache(data, path)
    expected = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "backslashreplace")
    assert path.read_bytes() == expected
    models["末批故障"] = {"cost": object()}
    sync._save_cache(data, path)
    assert path.read_bytes() == expected
    assert list(tmp_path.iterdir()) == [path]
