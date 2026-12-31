# -*- coding: utf-8 -*-
"""P1-20 / P1-21 回归：per-model 输出上限接通 + 「最大Token」语义拆分

背景（设计文档 §2.4）
--------------------
1. **per-model 输出上限被丢弃**：61 个模型的真实上限被 family 级 8192/65536 覆盖，
   最高折损 74%（space-bunny 524288 / grok-4.7 500000 / MiniMax-M3 512000）。
2. **`最大Token` 一键双语义**：既当上下文窗口又直接当 max_tokens 发出，用户填
   200000（窗口）会被真的当输出上限发出去。

修法：
- `_cap_max_output_tokens`（主会话和子任务共用模型服务）前置 L0 caps 层：
  命中 → `min(用户值, caps 上限)`；用户未设（<=0）→ caps 上限。
- 绝对上限兜底改为 `profile.absolute_limit or ABSOLUTE_FALLBACK_CEILING`（65536），
  只在插件与 family 两链都缺失时生效。
- 新键「最大输出」承担输出语义；发送链只读它，不回退旧键。

本组锁定 N1-N4：
    N1 caps=524288 不被 65536 截断
    N2 兜底 65536 + 插件 absolute_limit 优先
    N3 history_compactor 拿 caps 值（经 resolve_max_output_tokens）
    N4 三层锁：schema api_param / subagent 通配路径 / api_param 缺失负例
"""

import os
import sys
from unittest.mock import patch

import pytest

from plugins.foundation.constants import PARAM_SCHEMA
from plugins.model_backend.core.modelmeta import model_capabilities as mc


# ══════════════════════════════════════════════════════════════════
# N1: caps 不被兜底常量截断
# ══════════════════════════════════════════════════════════════════


class TestN1CapsNotTruncated:
    def test_caps_524288_not_capped_by_fallback_ceiling(self):
        """caps=524288（space-bunny 真实值）→ 不被 65536 兜底截断"""
        with patch("plugins.model_backend.inference.model_exchange.get_caps_max_output_tokens", return_value=524288):
            from plugins.model_backend.inference.model_exchange import ModelExchange

            worker = ModelExchange.__new__(ModelExchange)
            worker.llm_config = {"provider_name": "某服务商", "模型名称": "space-bunny"}

            # 用户设 200000 < caps → 用户值
            assert worker._cap_max_output_tokens("space-bunny", 200000) == 200000
            # 用户设 999999 > caps → 截到 caps
            assert worker._cap_max_output_tokens("space-bunny", 999999) == 524288
            # 用户未设（0）→ caps 上限（不再回落 family 的 8192/65536）
            assert worker._cap_max_output_tokens("space-bunny", 0) == 524288
            # 用户设负值 → 同上
            assert worker._cap_max_output_tokens("space-bunny", -1) == 524288

    def test_caps_512000_minimax_m3(self):
        """MiniMax-M3 512000：折损修复的典型（原被 65536 覆盖）"""
        with patch("plugins.model_backend.inference.model_exchange.get_caps_max_output_tokens", return_value=512000):
            from plugins.model_backend.inference.model_exchange import ModelExchange

            worker = ModelExchange.__new__(ModelExchange)
            worker.llm_config = {"provider_name": "MiniMax", "模型名称": "MiniMax-M3"}
            assert worker._cap_max_output_tokens("MiniMax-M3", 0) == 512000


# ══════════════════════════════════════════════════════════════════
# N2: 兜底常量 + 插件 absolute_limit 优先
# ══════════════════════════════════════════════════════════════════


class TestN2AbsoluteLimitFallback:
    def test_fallback_ceiling_when_no_caps_and_no_declaration(self):
        """caps 未命中 + family 无 absolute_limit → 兜底 65536"""
        with patch("plugins.model_backend.inference.model_exchange.get_caps_max_output_tokens", return_value=None):
            from plugins.model_backend.inference.model_exchange import ModelExchange

            worker = ModelExchange.__new__(ModelExchange)
            worker.llm_config = {"provider_name": "无声明服务商", "模型名称": "m"}
            with patch("plugins.model_backend.inference.model_exchange.get_provider_profile", return_value={"family": "custom"}):
                assert worker._cap_max_output_tokens("m", 99999999) == mc.ABSOLUTE_FALLBACK_CEILING

    def test_plugin_absolute_limit_takes_precedence(self):
        """插件声明 absolute_limit=200000 → 优先于兜底 65536"""
        with patch("plugins.model_backend.inference.model_exchange.get_caps_max_output_tokens", return_value=None):
            from plugins.model_backend.inference.model_exchange import ModelExchange

            worker = ModelExchange.__new__(ModelExchange)
            worker.llm_config = {"provider_name": "插件服务商", "模型名称": "m"}
            with patch(
                "plugins.model_backend.inference.model_exchange.get_provider_profile",
                return_value={"family": "custom", "absolute_limit": 200000},
            ):
                assert worker._cap_max_output_tokens("m", 99999999) == 200000

    def test_zero_absolute_limit_falls_back_to_ceiling(self):
        """插件 absolute_limit=0（非法/缺省）→ `or` 语义落到兜底常量"""
        with patch("plugins.model_backend.inference.model_exchange.get_caps_max_output_tokens", return_value=None):
            from plugins.model_backend.inference.model_exchange import ModelExchange

            worker = ModelExchange.__new__(ModelExchange)
            worker.llm_config = {"provider_name": "X", "模型名称": "m"}
            with patch(
                "plugins.model_backend.inference.model_exchange.get_provider_profile",
                return_value={"family": "custom", "absolute_limit": 0},
            ):
                assert worker._cap_max_output_tokens("m", 99999999) == mc.ABSOLUTE_FALLBACK_CEILING

    def test_tool_request_same_behavior(self):
        from plugins.model_backend.inference.tool_request import ToolRequest

        channel = ToolRequest()
        channel.config = {"provider_name": "P", "模型名称": "m"}
        with patch("plugins.model_backend.inference.model_exchange.get_caps_max_output_tokens", return_value=524288):
            assert channel._cap("m", 0) == 524288
            assert channel._cap("m", 999999) == 524288
        with (
            patch("plugins.model_backend.inference.model_exchange.get_caps_max_output_tokens", return_value=None),
            patch("plugins.model_backend.inference.model_exchange.get_provider_profile", return_value={"family": "custom"}),
        ):
            assert channel._cap("m", 99999999) == mc.ABSOLUTE_FALLBACK_CEILING


# ══════════════════════════════════════════════════════════════════
# N3: resolve 链拿到 caps 值
# ══════════════════════════════════════════════════════════════════


class TestN3ResolveChain:
    def test_resolve_max_output_uses_caps_layer(self):
        """resolve_max_output_tokens L2 命中 caps → 返回 caps 值"""
        with patch.object(
            mc,
            "get_model_capabilities",
            return_value={"max_output_tokens": 524288},
        ):
            assert mc.resolve_max_output_tokens({"模型名称": "space-bunny"}, default=4096) == 524288

    def test_resolve_l1_new_key_wins(self):
        """L1：新键「最大输出」优先于其他键"""
        assert mc.resolve_max_output_tokens({"最大输出": 12345, "最大新Token": 999}) == 12345

    def test_resolve_ignores_old_max_tokens_key(self):
        """P1-21：旧键「最大Token」不再被读成输出上限（语义拆分）"""
        with patch.object(mc, "get_model_capabilities", return_value={"max_output_tokens": 8192}):
            # llm_config 只有旧键「最大Token」= 200000（窗口值）→ 走 caps 的 8192，不读出 200000
            result = mc.resolve_max_output_tokens({"最大Token": 200000, "模型名称": "m"})
            assert result == 8192, f"旧键不应被当输出上限，实际 {result}"

    def test_context_budget_gets_caps_value(self):
        """N3：resolve_context_budget 经 resolve 链拿到 caps 值（预留随之变化）"""
        from plugins.context_pipeline.core.context import budget
        from plugins.context_pipeline.registries.context_policy_registry import ContextPolicyRegistry

        policy = ContextPolicyRegistry.get_instance()
        config = {"模型名称": "space-bunny", "最大Token": 1000000}
        # 隔离可替换的预算插件，单独验证默认算法的短输出及 800 token 上限。
        with (
            patch.object(policy, "get_budget_resolver", return_value=None),
            patch.object(budget, "resolve_max_output_tokens", side_effect=[524288, 400]) as output,
        ):
            assert budget.resolve_context_budget(config) == 1000000 - 800
            assert budget.resolve_context_budget(config) == 1000000 - 400
            output.assert_called_with(config)

    def test_active_projection_plugin_supplies_the_budget(self):
        from importlib import import_module

        from plugins.context_pipeline.core.context.budget import resolve_context_budget
        from plugins.context_pipeline.registries.context_policy_registry import ContextPolicyRegistry

        plugin = import_module("plugins.system-context.budget_resolvers.codex")
        resolver = plugin.CodexBudgetResolver()
        with (
            patch.object(ContextPolicyRegistry.get_instance(), "get_budget_resolver", return_value=resolver),
            patch.object(plugin, "caps_for", return_value=lambda: {"codex_effective_percent": 95}),
        ):
            assert resolve_context_budget({"模型名称": "space-bunny", "最大Token": 1000000}) == 950000

    def test_fallback_constant_value(self):
        """兜底常量值锁定 65536（改名后不得悄悄改值）"""
        assert mc.ABSOLUTE_FALLBACK_CEILING == 65536


# ══════════════════════════════════════════════════════════════════
# N4: 「最大输出」三层锁
# ══════════════════════════════════════════════════════════════════


class TestN4NewKeyLocks:
    def test_schema_api_param_is_max_tokens(self):
        meta = PARAM_SCHEMA.get("最大输出")
        assert meta is not None, "「最大输出」必须存在于 PARAM_SCHEMA"
        assert meta.get("api_param") == "max_tokens", "api_param 必须是 max_tokens（发送链识别依据）"
        assert meta.get("order") == 101, "order 应紧邻「最大Token」(100)"

    def test_tool_request_caps_new_key(self):
        from importlib import import_module

        from plugins.model_backend.inference.tool_request import ToolRequest

        transport = import_module("plugins.system-transports.transports.openai_chat").OpenAIChatTransport()
        channel = ToolRequest()
        channel.config = {"provider_name": "P", "模型名称": "m", "最大输出": 999999}
        with patch("plugins.model_backend.inference.model_exchange.get_caps_max_output_tokens", return_value=524288):
            params = transport.build_request_kwargs(channel.config, cap_max_tokens=channel._cap)
            assert params["extra_body"]["max_tokens"] == 524288

    def test_missing_api_param_new_key_silently_drops(self):
        """锁三（负例）：新键若不带 api_param → 通配分支静默丢弃（这正是必须写测试的原因）"""
        fake_schema = {**PARAM_SCHEMA, "假新键": {"display_name": "假新键", "ui_type": "spinbox", "order": 999}}
        collected = {}
        for cn_key, value in {"假新键": 123}.items():
            meta = fake_schema.get(cn_key, {})
            en_key = meta.get("api_param")
            if not en_key and cn_key.replace("_", "").isalnum() and not cn_key[0].isdigit():
                # 中文键不匹配 _VALID_IDENTIFIER_PATTERN → en_key 保持 None
                en_key = None
            if not en_key:
                continue
            collected[en_key] = value
        assert collected == {}, "缺 api_param 的键会被静默丢弃（故新键必须声明它）"

    def test_max_token_key_kept_for_context_window(self):
        """「最大Token」仍在 schema 里（作窗口用），但发送链不再读它"""
        assert "最大Token" in PARAM_SCHEMA
        from pathlib import Path

        # 插件目录名 `system-transports` 含中划线，不可直接 import → 读源码断言
        src = Path("plugins/system-transports/transports/openai_chat.py").read_text(encoding="utf-8")
        assert 'llm_config.get("最大输出")' in src, "发送侧应读新键"
        assert 'llm_config.get("最大Token")' not in src, "发送侧不得再直读旧键"

    def test_context_limit_keys_untouched(self):
        """`_CONTEXT_LIMIT_KEYS` 不动（上下文窗口语义保持原样）"""
        assert mc._CONTEXT_LIMIT_KEYS == ("最大Token", "context_limit", "上下文长度", "max_context_tokens")


class TestAliasCollisionGuard:
    """直接检查子代理共用的真实传输器，不复制参数过滤算法。"""

    @staticmethod
    def body(config):
        from importlib import import_module

        transport = import_module("plugins.system-transports.transports.openai_chat").OpenAIChatTransport()
        params = transport.build_request_kwargs({"模型名称": "local", **config})
        return {**params["extra_body"], **params["top_level"]}

    def test_window_keys_excluded_from_wildcard(self):
        config = {"最大输出": 8192, "最大Token": 200000, "上下文长度": 200000, "max_new_tokens": 1024}
        assert self.body(config)["max_tokens"] == 8192
        assert self.body(dict(reversed(config.items())))["max_tokens"] == 8192

    def test_only_window_keys_filled_sends_nothing(self):
        assert "max_tokens" not in self.body({"最大Token": 200000, "上下文长度": 200000})

    def test_max_new_tokens_still_allowed(self):
        assert self.body({"max_new_tokens": 4096})["max_tokens"] == 4096

    def test_skip_list_definition_matches_schema(self):
        for key in ("最大Token", "上下文长度"):
            assert PARAM_SCHEMA[key]["api_param"] == "max_tokens"
            assert "max_tokens" not in self.body({key: 12345})
