"""全局设置搜索。索引只存路径和路由，不保留页面、控件或配置值。"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import NamedTuple

from loguru import logger


class Setting(NamedTuple):
    tab: str
    path: tuple[str, ...]
    key: str = ""
    plugin: str = ""
    card: str = ""
    section: str = "auto"

    @property
    def title(self):
        return self.path[-1]

    @property
    def breadcrumb(self):
        return " › ".join(self.path[:-1])


def _norm(text):
    return "".join(text.casefold().split())


def _items(info) -> Iterator[tuple[str, tuple[str, ...], list[str]]]:
    """自定义卡与独立页使用相同的声明。读取失败只影响该面板。"""
    try:
        items = info.metadata.get("search_items", ())
        if callable(items):
            items = items()
        if not isinstance(items, Iterable):
            return
        for item in items:
            if not isinstance(item, dict):
                continue
            key, path = item.get("key"), item.get("path")
            if not isinstance(key, str) or not key or not isinstance(path, (tuple, list)) or not path:
                continue
            if not all(isinstance(part, str) and part.strip() for part in path):
                continue
            keywords = item.get("keywords", ())
            if isinstance(keywords, str):
                keywords = [keywords]
            yield key, tuple(path), [k for k in keywords if isinstance(k, str)]
    except Exception as exc:
        logger.warning(f"[设置搜索] {info.plugin_name} 搜索声明无效: {exc}")


def _extend(path, title):
    return path if not title or path[-1] == title else (*path, title)


class SettingsIndex:
    def __init__(self, owner, cards, schemas, display):
        self._entries = []
        self._plugins = []
        self._thresholds = []
        self.nav_terms = {}
        for group, tabs in owner.NAV_GROUPS:
            for tab, label, _ in tabs:
                if tab == "plugins" and not owner._has_plugins:
                    continue
                path = (group, label)
                terms = [*path, tab, owner._NAV_KEYWORDS.get(tab, "")]
                self._add(Setting(tab, path), tab, terms[-1])
                for key, (section, title, words) in owner._NAV_ROWS.get(tab, {}).items():
                    prefix = (*path, *section) if isinstance(section, tuple) else _extend(path, section)
                    terms.extend((*prefix[2:], title, words))
                    self._add(Setting(tab, (*prefix, title), key), words)
                self.nav_terms[tab] = _norm("".join(terms))

        custom = {}
        for card in cards:
            if not card.metadata.get("auto_config_card"):
                custom.setdefault(card.plugin_name, []).append(card)
        by_name = {s.plugin_name: s for s in schemas}
        for info in owner._nav_plugins:
            name = info.name
            label = display(info.manifest) or name
            schema = by_name.get(name)
            panels = custom.get(name, ())
            aliases = info.manifest.get("keywords")
            tags = [s for s in aliases if isinstance(s, str)] if isinstance(aliases, list) else []
            base = ("插件设置", label)
            if schema:
                tags.append(schema.title)
            titles = [p.title for p in panels]
            if schema:
                titles.append(schema.title)
            start = len(self._entries)
            self._add(Setting("plugins", base, plugin=name), *tags)
            path = (*base, "配置")
            custom_keys = set()
            for panel in panels:
                route = dict(plugin=name, card=panel.card_id, section="config")
                prefix = _extend(path, panel.title)
                self._add(Setting("plugins", prefix, **route), *tags)
                for key, parts, keywords in _items(panel):
                    custom_keys.add(key)
                    self._add(Setting("plugins", (*prefix, *parts), key, **route), *keywords, *tags)
            if schema:
                # 表单通常有大量同路径字段。共享路径前缀，只处理一次分组与插件名。
                prefixes = {}
                pipeline = []
                for field in schema.form_fields:
                    if isinstance(field.pipeline, dict):
                        pipeline.append(field)
                    if field.key in custom_keys:
                        continue
                    group = field.collapsed_group
                    if group not in prefixes:
                        # 单卡插件的旧清单也显示实际卡片名。多卡共用清单时由控件标识解析。
                        form_path = _extend(path, panels[0].title) if len(panels) == 1 else path
                        prefix = _extend(form_path, group)
                        terms = "\n".join(_norm(t) for t in (*prefix, name, *tags) if t)
                        prefixes[group] = prefix, terms
                        if group:
                            self._add(Setting("plugins", prefix, "", name, "", "config"), *tags)
                    prefix, terms = prefixes[group]
                    label_text = field.label or field.key
                    title = _norm(label_text)
                    item = Setting("plugins", (*prefix, label_text), field.key, name, "", "config")
                    self._entries.append((item, title, f"{title}\n{field.key.casefold()}\n{terms}"))
                if pipeline and not getattr(info, "load_blocked", False):
                    self._add_thresholds(name, label, pipeline)
            if info.manifest.get("capabilities"):
                self._add(Setting("plugins", (*base, "权限"), plugin=name, section="perms"))
            self._add(Setting("plugins", (*base, "关于"), plugin=name, section="about"))
            # 先按插件排除整个子树，避免每个按键遍历所有字段。
            rows = self._entries[start:]
            del self._entries[start:]
            self._plugins.append(
                (name, (_norm(name), _norm(label)), [_norm(t) for t in titles], "\n".join(row[2] for row in rows), rows)
            )
        for tab, info in owner._plugin_tab_infos.items():
            path = ("插件与集成", info.title)
            self.nav_terms[tab] = _norm("".join(path) + tab)
            self._add(Setting(tab, path), info.plugin_name)
            for key, parts, keywords in _items(info):
                self._add(Setting(tab, (*path, *parts), key), *keywords)

    def _add_thresholds(self, name, label, fields):
        from ....dependencies import extensions_manager

        try:
            if not extensions_manager().is_enabled(name):
                return
        except Exception:
            return
        # 与工作台一致：阈值统一按百分比展示，独立单位选择只在插件表单中出现。
        units = {str(field.pipeline.get("unit_field") or "") for field in fields}
        groups = {str(field.pipeline.get("group") or name) for field in fields}
        for field in fields:
            if field.pipeline.get("role") == "plain" and field.key in units:
                continue
            group = field.pipeline.get("group") or name
            group_label = label if len(groups) == 1 else f"{label} · {group}"
            path = ("模型与对话", "上下文", "预算触发", group_label)
            item = Setting("context", (*path, field.label or field.key), f"{name}::{field.key}")
            terms = "\n".join(_norm(t) for t in (*item.path, item.key))
            self._thresholds.append((item, _norm(item.title), terms))

    def _add(self, item, *aliases):
        title = _norm(item.title)
        search = "\n".join(_norm(t) for t in (*item.path, item.key, item.plugin, *aliases) if t)
        self._entries.append((item, title, search))

    def candidates(self, words):
        """第一页沿用现有导航优先级，详细结果保留所有候选，包括同名字段。"""
        exact, cards, matches, groups = set(), set(), set(), []
        query = "".join(words)
        for name, names, headings, text, rows in self._plugins:
            if words[0] not in text or (len(words) > 1 and not all(w in text for w in words[1:])):
                continue
            groups.append(rows)
            matches.add(name)
            if query in names:
                exact.add(name)
            elif any(words[0] in t and (len(words) == 1 or all(w in t for w in words[1:])) for t in headings):
                cards.add(name)
        return exact or cards or matches, groups

    def results(self, words, groups):
        query = "".join(words)
        ranked = [[], [], [], [], []]
        for rows in (self._entries, *groups, self._thresholds):
            # 精确搜索插件时，自己的设置项排在仅说明文字提到它的快捷键之前。
            exact_plugin = bool(rows and rows[0][0].plugin and query in (rows[0][1], rows[0][0].plugin.casefold()))
            for item, title, search in rows:
                if title == query or (item.key and item.key.casefold() == query):
                    rank = 0
                elif len(words) == 1:
                    if query not in search:
                        continue
                    rank = 1 if query in title else 3
                elif all(w in search for w in words):
                    rank = 2 if any(w in title for w in words) else 3
                else:
                    continue
                if not item.key and item.section == "auto" and (query == item.plugin.casefold() or query == title):
                    rank = 0
                elif rank == 3 and not item.key and item.section in ("about", "perms"):
                    rank = 4
                elif rank == 3 and exact_plugin:
                    rank = 2
                ranked[rank].append(item)
        result = [row for bucket in ranked for row in bucket]
        # 宽泛关键词优先列出整页，保留原来的方向键导航顺序。
        if query in {"密钥", "模型", "api", "apikey", "key", "token"}:

            def priority(item):
                if query == "密钥" and item.tab == "personal":
                    return 4
                if item.key or item.plugin:
                    return 3
                return 0 if item.tab == "provider" else 1 if item.tab == "context" else 2

            result.sort(key=priority)
        return result
