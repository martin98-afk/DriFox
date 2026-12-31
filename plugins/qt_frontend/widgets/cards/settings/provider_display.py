"""原生卡片和网页共用的供应商分组、图标与同名配置显示顺序。"""

from loguru import logger

from ....dependencies import provider_catalog, provider_profiles

# 服务商列表分组顺序（首个命中判据即归该组）
_GROUP_ORDER = ("OAuth", "Coding Plan", "本地", "API")
_GROUP_COLORS = {
    "OAuth": "#9b59b6",
    "Coding Plan": "#f39c12",
    "本地": "#2ecc71",
    "API": "#0078d4",
}

# 能力类型 → 中文组头文案。只是显示名映射，不是白名单：任意新字符串自动成组。
_CAPABILITY_LABELS = {
    "image_generation": "图像生成",
    "video_generation": "视频生成",
    "speech_generation": "语音合成",
    "speech_recognition": "语音识别",
}


def capability_sections_for_wall() -> list:
    """按注册表次序返回已声明的非聊天能力及其显示名。"""
    try:
        types = provider_catalog.capability_types()
    except Exception as e:
        logger.warning(f"capability_sections_for_wall 异常，能力组降级为空: {e}")
        return []
    return [(t, _CAPABILITY_LABELS.get(t, t)) for t in types]


def _group_of(provider_name: str, info: dict, p=None) -> str:
    """判定一条服务商配置所属分组

    判据全部来自插件声明（零服务商硬编码）：
      ⓪ 显式声明  ← capabilities["list_group"] ∈ 分组名（优先，覆盖自动判据；
                    用于「有用量查询但非订阅制」的服务商，如 OpenCode Zen）
      ① OAuth       ← capabilities["login_hook"] 存在
      ② Coding Plan ← coding_plan_fetcher 非空，或名称含 "-coding"（自定义命名兜底）
      ③ 本地        ← 认证方式 none 或 API_URL 含 localhost
      ④ API         ← 其余
    """
    if p is None:
        try:
            p = provider_catalog.get(provider_name)
        except Exception:
            pass
    caps = getattr(p, "capabilities", None) or {}
    declared = str(caps.get("list_group", "") or "")
    if declared in _GROUP_ORDER:
        return declared
    if caps.get("login_hook"):
        return "OAuth"
    if getattr(p, "coding_plan_fetcher", None) or "-coding" in str(provider_name or "").lower():
        return "Coding Plan"
    api_url = str(info.get("API_URL", "") or "").lower()
    if str(info.get("认证方式", "") or "").lower() == "none" or "localhost" in api_url:
        return "本地"
    return "API"


def _ordered_groups(chat, capabilities):
    for group in _GROUP_ORDER:
        if group in chat:
            yield group, group, _GROUP_COLORS[group], chat[group]
    if capabilities:
        labels = dict(capability_sections_for_wall())
        # 插件已卸载或自定义能力无注册声明时，已保存配置仍须可见、可编辑。
        for key in capabilities:
            labels.setdefault(key, _CAPABILITY_LABELS.get(key, key))
        for key, label in labels.items():
            if key in capabilities:
                yield key, label, "", capabilities[key]


def saved_provider_groups(providers):
    """按配置插入顺序编同名后缀，再分组。搜索和分组不能改变后缀。"""
    chat, capabilities, counts = {}, {}, {}
    for config_id, info in providers.items():
        name = info.get("provider_name", config_id)
        suffix = counts.get(name, 0)
        counts[name] = suffix + 1
        capability = provider_profiles.resolve_capability_type(info)
        if capability == "chat":
            rows = chat.setdefault(_group_of(name, info), [])
        else:
            rows = capabilities.setdefault(capability, [])
        rows.append((config_id, info, suffix, capability))
    return _ordered_groups(chat, capabilities)


def provider_wall_groups():
    """模板直接使用本次取到的定义，避免每项重新查询注册表。"""
    try:
        definitions = provider_catalog.all()
    except Exception:
        definitions = []
    chat, capabilities = {}, {}
    for provider in definitions:
        capability = str(getattr(provider, "capability_type", "chat") or "chat")
        if capability != "chat":
            capabilities.setdefault(capability, []).append(provider)
            continue
        info = {"认证方式": getattr(provider, "auth_type", ""), "API_URL": getattr(provider, "api_url", "")}
        group = _group_of(provider.name, info, provider)
        chat.setdefault(group, []).append(provider)
    return _ordered_groups(chat, capabilities)


def _remember_icon(cache: dict, key: tuple, uri: str) -> None:
    """插件和服务商可反复换名，不把全部历史名称和图标留在类上。"""
    if not isinstance(key[0], str) or len(key[0]) > 512 or len(uri) > 64 * 1024:
        return
    cache[key] = uri
    while len(cache) > 128:
        cache.pop(next(iter(cache)))


_PROVIDER_ICON_CACHE: dict = {}


def provider_icon_uri(provider_name: str, size: int) -> str:
    """按主题和当前图标实例缓存，服务商热装或变更图标后重新编码。"""
    try:
        import base64

        from PyQt5.QtCore import QBuffer, QIODevice

        from ....qt.config import isDarkTheme
        from ....utils.provider_icons import get_provider_icon

        cache = _PROVIDER_ICON_CACHE
        icon = get_provider_icon(provider_name)
        if icon is None or icon.isNull():
            return ""
        key = (provider_name, bool(isDarkTheme()), icon.cacheKey(), size)
        if key in cache:
            cache[key] = cache.pop(key)
            return cache[key]
        pixmap = icon.pixmap(size, size)
        if pixmap.isNull():
            return ""
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        if not pixmap.save(buf, "PNG"):
            return ""
        uri = "data:image/png;base64," + base64.b64encode(bytes(buf.data())).decode("ascii")
        _remember_icon(cache, key, uri)
        return uri
    except Exception:
        return ""


def provider_letter(provider_name: str) -> str:
    letters = ""
    for part in provider_name.split():
        if not part or part in ("(", ")", "（", "）"):
            continue
        for ch in part:
            if ch.isalpha():
                letters += ch
                break
        if len(letters) >= 2:
            break
    return letters


def provider_color(provider_name: str) -> str:
    colors = ["#0078d4", "#e74c3c", "#2ecc71", "#9b59b6", "#f39c12", "#1abc9c", "#34495e"]
    hash_val = sum(ord(c) for c in provider_name)
    return colors[hash_val % len(colors)]
