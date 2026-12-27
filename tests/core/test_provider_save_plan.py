# -*- coding: utf-8 -*-
"""服务商保存计划纯函数（P1-11）单元测试 —— 无 Qt 依赖

覆盖 build_provider_save_plan 与 collect_extra_fields 的规则：
- confirm_clear 触发 / 不触发
- payload 六键恒存在（含空串）
- extra_fields 透传（空串覆盖）
- config_id 保留 / 新建态不写
- 模型列表空串（显式清空）
"""

from plugins.conversation_engine.core.modelmeta.provider_save_plan import (
    FORM_KEYS,
    build_provider_save_plan,
    collect_extra_fields,
    is_model_disabled,
)


def _form(**overrides):
    base = {
        "api_url": "https://api.example.com/v1",
        "api_key": "sk-1",
        "model": "m1",
        "auth_type": "bearer",
        "name": "我的配置",
        "models": ["m1", "m2"],
    }
    base.update(overrides)
    return base


# ══════════════════════════════════════════════════════════════════
# confirm_clear
# ══════════════════════════════════════════════════════════════════


def test_confirm_clear_triggered_when_clearing_nonempty_list():
    """清空列表 + 旧列表非空 → 需要确认"""
    plan = build_provider_save_plan(_form(models=[]), {"模型列表": ["m1"]}, {})
    assert plan["confirm_clear"] is True


def test_confirm_clear_not_triggered_when_old_list_empty():
    """旧列表本来就空 → 不需要确认（没有「恢复旧数据」的风险）"""
    plan = build_provider_save_plan(_form(models=[]), {"模型列表": []}, {})
    assert plan["confirm_clear"] is False


def test_confirm_clear_not_triggered_when_models_present():
    """列表非空 → 不需要确认"""
    assert build_provider_save_plan(_form(), {"模型列表": ["m0"]}, {})["confirm_clear"] is False


def test_confirm_clear_when_old_info_lacks_models_key():
    """旧配置无「模型列表」键 → 视为空，不触发确认"""
    assert build_provider_save_plan(_form(models=[]), {}, {})["confirm_clear"] is False


# ══════════════════════════════════════════════════════════════════
# payload 组装
# ══════════════════════════════════════════════════════════════════


def test_payload_six_keys_always_present_even_empty():
    """六键恒存在：表单值全空也要写出空串（显式清空），不得省略键

    P1-9：「模型名称」由 plan 自动维护——空 model + 非空启用列表会补首项，
    故纯空场景需同时传 models=[]（启用列表空才保持空串）。
    """
    plan = build_provider_save_plan(
        _form(api_url="", api_key="", model="", auth_type="", name="", models=[]),
        {},
        {},
    )
    payload = plan["payload"]
    for key in FORM_KEYS:
        assert key in payload, f"六键必须恒存在，缺 {key}"
        # capability_type 有非空缺省：未选类型 = 显式 "chat"（非空串同样是显式值）
        expected = "chat" if key == "capability_type" else ""
        assert payload[key] == expected


def test_payload_disabled_models_always_written_and_model_name_maintained():
    """P1-9 三态：模型关闭列表恒写；「模型名称」自动维护（保持/切首项/置空）"""
    # ① 存档 model 在启用列表 → 保持
    p = build_provider_save_plan(_form(model="m1"), {}, {}, disabled_models=["m2"])
    assert p["payload"]["模型关闭列表"] == ["m2"]
    assert p["payload"]["模型名称"] == "m1"

    # ② 存档 model 被关闭（不在启用列表）→ 自动切启用首项
    p = build_provider_save_plan(_form(model="m2"), {}, {}, disabled_models=["m2"])
    assert p["payload"]["模型名称"] == "m1"

    # ③ 启用列表空（全关/空表）→ 置空串
    p = build_provider_save_plan(
        _form(model="m1", models=["m1"]), {}, {}, disabled_models=["m1"]
    )
    assert p["payload"]["模型名称"] == ""
    assert p["payload"]["模型关闭列表"] == ["m1"]

    # ④ 默认不传 disabled → 恒写空列表（全部启用）
    p = build_provider_save_plan(_form(), {}, {})
    assert p["payload"]["模型关闭列表"] == []


def test_payload_strips_whitespace():
    """表单值应去除首尾空白（与改动前的 .strip() 行为一致）"""
    payload = build_provider_save_plan(
        _form(api_url="  https://x/v1  ", api_key=" sk-2 ", model=" m2 ", name=" 名字 "),
        {},
        {},
    )["payload"]
    assert payload["API_URL"] == "https://x/v1"
    assert payload["API_KEY"] == "sk-2"
    assert payload["模型名称"] == "m2"
    assert payload["name"] == "名字"


def test_payload_extra_fields_pass_through_including_empty():
    """extra_fields 透传：空串同样是有效值（覆盖语义），不被丢弃"""
    payload = build_provider_save_plan(_form(), {}, {"server_id": "", "cookie": "abc"})["payload"]
    assert payload["server_id"] == "", "空串必须透传（清空生效）"
    assert payload["cookie"] == "abc"


def test_payload_config_id_preserved_in_edit_mode():
    """编辑态：旧 config_id 写入 payload（供 apply_provider_save 判断是否改过 KEY）"""
    payload = build_provider_save_plan(_form(), {"config_id": "abc12345"}, {})["payload"]
    assert payload["config_id"] == "abc12345"


def test_payload_config_id_absent_for_new_provider():
    """新建态：旧信息无 config_id → payload 不写该键（防止伪造陈旧 id）"""
    payload = build_provider_save_plan(_form(), {}, {})["payload"]
    assert "config_id" not in payload


def test_payload_models_empty_list_is_explicit():
    """模型列表恒写入：空列表也是显式值（不是「省略键」）"""
    payload = build_provider_save_plan(_form(models=[]), {"模型列表": ["m1"]}, {})["payload"]
    assert payload["模型列表"] == []


def test_payload_models_copied_not_aliased():
    """模型列表应复制：调用方后续改动自己的列表不应影响 payload"""
    models = ["m1"]
    payload = build_provider_save_plan(_form(models=models), {}, {})["payload"]
    models.append("m2")
    assert payload["模型列表"] == ["m1"]


# ══════════════════════════════════════════════════════════════════
# collect_extra_fields
# ══════════════════════════════════════════════════════════════════


class _FakeEditor:
    def __init__(self, text: str):
        self._text = text

    def text(self) -> str:
        return self._text


def test_collect_extra_fields_only_current_provider():
    """只收当前服务商的行；别的服务商同名键不写入"""
    rows = {
        ("目标服务商", "server_id"): (None, "e1"),
        ("其他服务商", "server_id"): (None, "e2"),
        ("其他服务商", "cookie"): (None, "e3"),
    }
    editors = {"e1": _FakeEditor("keep"), "e2": _FakeEditor("x"), "e3": _FakeEditor("y")}
    out = collect_extra_fields("目标服务商", rows.items(), lambda a: editors.get(a))
    assert out == {"server_id": "keep"}


def test_collect_extra_fields_empty_string_kept():
    """有编辑器 + 值为空 → 仍写入空串（P0-6：清空是显式意图）"""
    rows = {("目标服务商", "server_id"): (None, "e1")}
    out = collect_extra_fields("目标服务商", rows.items(), lambda a: _FakeEditor(""))
    assert out == {"server_id": ""}


def test_collect_extra_fields_missing_editor_skipped():
    """编辑器缺失（行未创建）→ 不写入，交给 merge 保留旧值"""
    rows = {("目标服务商", "server_id"): (None, "e1")}
    out = collect_extra_fields("目标服务商", rows.items(), lambda a: None)
    assert out == {}


def test_collect_extra_fields_strips_values():
    """值应去除首尾空白"""
    rows = {("目标服务商", "cookie"): (None, "e1")}
    out = collect_extra_fields("目标服务商", rows.items(), lambda a: _FakeEditor("  abc  "))
    assert out == {"cookie": "abc"}


# ══════════════════════════════════════════════════════════════════
# 双开关 + fetch_meta（波7）
# ══════════════════════════════════════════════════════════════════


def test_payload_writes_both_switches_always():
    """双开关恒写 bool：True/False 都要写入（False = 显式关，缺键则关不掉）"""
    on = build_provider_save_plan(_form(auto_refresh=True, health_check=False), {}, {})["payload"]
    assert on["自动刷新模型"] is True
    assert on["健康检查"] is False

    off = build_provider_save_plan(_form(), {}, {})["payload"]
    assert off["自动刷新模型"] is False
    assert off["健康检查"] is False


def test_payload_carries_fetch_meta_when_present():
    """手动刷新元数据携带时 → 写「上次模型刷新」+「模型刷新状态」"""
    payload = build_provider_save_plan(
        _form(fetch_meta={"ts": "2026-10-09 12:00:00", "status": "ok"}),
        {},
        {},
    )["payload"]
    assert payload["上次模型刷新"] == "2026-10-09 12:00:00"
    assert payload["模型刷新状态"] == "ok"


def test_payload_omits_fetch_meta_when_absent():
    """未刷过（无 meta / 空 dict）→ 不写这两个键（不覆盖旧值）"""
    for meta in ({}, None):
        payload = build_provider_save_plan(_form(fetch_meta=meta), {}, {})["payload"]
        assert "上次模型刷新" not in payload
        assert "模型刷新状态" not in payload


def test_payload_partial_fetch_meta():
    """meta 只有 ts（status 缺失）→ 只写时间戳，不写状态"""
    payload = build_provider_save_plan(_form(fetch_meta={"ts": "2026-10-09 12:00:00"}), {}, {})["payload"]
    assert payload["上次模型刷新"] == "2026-10-09 12:00:00"
    assert "模型刷新状态" not in payload

# ══════════════════════════════════════════════════════════════════
# is_model_disabled（当前模型豁免不得复活已关闭模型）
# ══════════════════════════════════════════════════════════════════

def test_is_model_disabled_membership():
    info = {"模型关闭列表": ["m-b", "m-c"]}
    assert is_model_disabled("m-b", info) is True
    assert is_model_disabled("m-a", info) is False
    assert is_model_disabled("", info) is False


def test_is_model_disabled_tolerates_legacy_string_and_missing_key():
    """磁盘旧数据：关闭列表是字符串字面量；键缺失 = 全部启用。"""
    assert is_model_disabled("m-b", {"模型关闭列表": "['m-b']"}) is True
    assert is_model_disabled("m-b", {}) is False
    assert is_model_disabled("m-b", {"模型关闭列表": []}) is False
    # 非法字符串形态不抛异常，按未关闭处理
    assert is_model_disabled("m-b", {"模型关闭列表": "not-a-list"}) is False
