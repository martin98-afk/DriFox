"""能力搜索的排序、隔离和索引更新。"""

from unittest import TestCase
from unittest.mock import patch

from drifox_zero.capabilities import metadata


def _entry(cid, summary, surfaces, **contract):
    return {"id": cid, "summary": summary, "surfaces": surfaces, "contract": contract}


class ContractSearchTest(TestCase):
    def setUp(self):
        index = {
            "history.reader": _entry("history.reader", "消息", ["tool"], queries=["查找历史"]),
            "history.read": _entry("history.read", "读取历史", ["ui", "tool"], actions=["get"]),
            "b": _entry("b", "历史", [], returns="History.Read"),
            "a": _entry("a", "历史", [], returns="History.Read"),
        }
        self.load = self.enterContext(patch.object(metadata, "capability_index", return_value=index))
        metadata._public_index.cache_clear()
        self.addCleanup(metadata._public_index.cache_clear)

    def test_exact_prefix_surface_terms_and_ties(self):
        def ids(query, **options):
            return [item["id"] for item in metadata.search(query, **options)]

        self.assertEqual(ids(" History.Read "), ["history.read", "history.reader", "a", "b"])
        self.assertEqual(ids("History.ReAd", surface="ui", limit=2), ["history.read", "a"])
        self.assertEqual(ids("查找历史记录"), ["history.reader", "a", "b", "history.read"])
        self.assertEqual(ids("get"), ["history.read"])
        self.assertEqual(ids("missing"), [])
        self.load.assert_called_once_with()

    def test_results_are_detached_and_refresh_together(self):
        result = metadata.search("get")[0]
        result["contract"]["actions"].clear()
        result["surfaces"].clear()
        self.assertEqual(metadata.describe("history.read")["contract"]["actions"], ["get"])
        self.assertEqual(metadata.search("get", surface="other"), [])
        self.load.return_value = {"new": _entry("new", "替换", [], actions=["get"])}
        metadata._public_index.cache_clear()
        self.assertEqual(metadata.describe("history.read"), {})
        self.assertEqual(metadata.search("get")[0]["id"], "new")
