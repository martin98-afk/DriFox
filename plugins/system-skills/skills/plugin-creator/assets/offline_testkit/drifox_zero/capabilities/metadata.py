"""运行时、插件制作和命令行共用的公开契约。查询不导入目标插件，不构建能力实例。"""

from __future__ import annotations

import json
import re
from copy import deepcopy
from functools import lru_cache
from pathlib import Path

from drifox_zero.capabilities import catalog
from drifox_zero.distribution import installed, root
from drifox_zero.loaders._source_file import read_manifest_bytes
from drifox_zero.plugin_deps import PLUGIN_NAME_RE


def read_manifest(directory: Path) -> dict:
    raw = read_manifest_bytes(directory / ".drifox-plugin/plugin.json")
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("plugin.json 顶层必须是对象")
    return data


def _manifests(directory: Path, *, follow_links=True):
    for path in sorted(directory.glob("*/.drifox-plugin/plugin.json")):
        if not follow_links and path.parent.parent.is_symlink():
            continue
        try:
            manifest = read_manifest(path.parent.parent)
        except OSError, ValueError, RecursionError:
            continue
        name = manifest.get("name")
        if isinstance(name, str) and PLUGIN_NAME_RE.fullmatch(name):
            yield name, manifest


def _service_entry(owner, cid, contract, caps, source):
    if not isinstance(contract, dict) or not isinstance(caps, list) or cid not in caps:
        return None
    if catalog.service_owner(cid) != owner:
        return None
    sides = contract.get("surfaces", [])
    if not isinstance(sides, list) or not all(isinstance(side, str) and side.isidentifier() for side in sides):
        return None
    # 只展示契约字段，不把插件自定义配置或终端控制符带入诊断。
    fields = {}
    for key in ("summary", "signature", "returns", "example", "version"):
        value = contract.get(key, "")
        if key == "version" and type(value) is int:
            fields[key] = value
        elif not isinstance(value, str) or not value.isprintable():
            return None
        elif value:
            fields[key] = value
    return {
        "id": cid,
        "owner": owner,
        "source": source,
        "kind": "service",
        "modes": [],
        "style": "factory",
        "level": "high",
        "surfaces": sides,
        "summary": fields.pop("summary", ""),
        "contract": fields,
    }


def capability_index(user_root: Path | None = None) -> dict[str, dict]:
    """按需列出用户服务契约，但不覆盖随包声明，不改变运行时能力表。"""
    index = {}
    for owner, manifest in installed().items():
        exports = manifest["system_services"]
        for cid, spec in exports.get("provides", {}).items():
            index[cid] = {
                "id": cid,
                "owner": owner,
                "kind": "capability",
                "source": "system",
                "modes": exports.get("modes", ["*"]),
                "style": spec.get("style", "factory"),
                "level": spec["level"],
                "surfaces": spec["surfaces"],
                "summary": spec["summary"],
                "contract": spec.get("contract", {}),
            }
    for source, directory in (("system", root() / "plugins"), ("user", user_root)):
        if directory is None:
            continue
        for owner, manifest in _manifests(directory, follow_links=source == "user"):
            contracts = manifest.get("service_contracts")
            if not isinstance(contracts, dict):
                continue
            for cid, contract in contracts.items():
                entry = _service_entry(owner, cid, contract, manifest.get("capabilities"), source)
                if entry is not None:
                    index.setdefault(cid, entry)
    return deepcopy(dict(sorted(index.items())))


@lru_cache(maxsize=1)
def _public_index():
    # 与契约共用一次缓存失效。只存可搜索的公开字段，不保留查询或池的授权状态。
    index = capability_index()
    rows = []
    for cid, item in index.items():
        contract = item["contract"]
        text = " ".join(
            [
                cid,
                item["summary"],
                contract.get("returns", ""),
                *contract.get("actions", []),
                *contract.get("queries", []),
            ]
        ).casefold()
        rows.append((cid, item["surfaces"], text))
    rows.sort(key=lambda row: row[0])
    return index, rows


def describe(cid: str) -> dict:
    item = _public_index()[0].get(cid)
    if item is not None:
        return deepcopy(item)
    return {}


def search(query: str, *, surface: str = "", limit: int = 12) -> list[dict]:
    """按完整 ID、前缀、中文词对和显式关键词排序。只枚举分发声明。"""
    if (
        not isinstance(query, str)
        or not query.strip()
        or len(query) > 160
        or type(limit) is not int
        or not 1 <= limit <= 50
    ):
        raise ValueError("查询需要 1 到 160 个字符，返回数量为 1 到 50")
    query = query.strip().casefold()
    terms = set(re.findall(r"[a-z0-9_]+", query))
    for part in re.findall(r"[一-龥]+", query):
        terms.update(part[i : i + 2] for i in range(len(part) - 1))
    # ID 已升序，同分只保留前 limit 项。大范围匹配不再创建逐行排序元组。
    buckets: dict[int, list[str]] = {}
    index, rows = _public_index()
    single = terms == {query}
    for cid, surfaces, text in rows:
        if surface and surfaces and surface not in surfaces:
            continue
        contains = query in text
        if single:
            hits = contains
        else:
            hits = 0
            for term in terms:
                hits += term in text
        if not hits and not contains:
            continue
        score = 1000 * (cid == query) + 100 * cid.startswith(query) + 30 * contains + hits
        bucket = buckets.get(score)
        if bucket is None:
            buckets[score] = [cid]
        elif len(bucket) < limit:
            bucket.append(cid)
    result = []
    for score in sorted(buckets, reverse=True):
        result.extend(deepcopy(index[cid]) for cid in buckets[score][: limit - len(result)])
        if len(result) == limit:
            break
    return result
