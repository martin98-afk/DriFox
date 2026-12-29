"""全局设置搜索。索引只存路径和路由，不保留页面、控件或配置值。"""

from __future__ import annotations

from dataclasses import dataclass

from loguru import logger


@dataclass(frozen=True, slots=True)
class Setting:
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


def _items(info):
    """自定义卡与独立页使用相同的声明。读取失败只影响该面板。"""
    try:
        items = info.metadata.get("search_items", ())
        if callable(items):
            items = items()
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
        self._seen = set()
        for group, tabs in owner.NAV_GROUPS:
            for tab, label, _ in tabs:
                if tab == "plugins" and not owner._has_plugins:
                    continue
                path = (group, label)
                self._add(Setting(tab, path), tab, owner._NAV_KEYWORDS.get(tab, ""))
                for key, (section, title, words) in owner._NAV_ROWS.get(tab, {}).items():
                    self._add(Setting(tab, (*_extend(path, section), title), key), words)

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
                fields = schema.form_fields
                for field in fields:
                    if field.key in custom_keys:
                        continue
                    route = dict(plugin=name, section="config")
                    prefix = _extend(path, field.collapsed_group)
                    if field.collapsed_group:
                        self._add(Setting("plugins", prefix, **route), *tags)
                    self._add(Setting("plugins", (*prefix, field.label or field.key), field.key, **route), *tags)
            if info.manifest.get("capabilities"):
                self._add(Setting("plugins", (*base, "权限"), plugin=name, section="perms"))
            self._add(Setting("plugins", (*base, "关于"), plugin=name, section="about"))
            # 先按插件排除整个子树，避免每个按键遍历所有字段。
            rows = self._entries[start:]
            del self._entries[start:]
            self._plugins.append((name, (_norm(name), _norm(label)), [_norm(t) for t in titles],
                                  "\n".join(row[2] for row in rows), rows))
        for tab, info in owner._plugin_tab_infos.items():
            path = ("插件与集成", info.title)
            self._add(Setting(tab, path), info.plugin_name)
            for key, parts, keywords in _items(info):
                self._add(Setting(tab, (*path, *parts), key), *keywords)
        self._seen.clear()

    def _add(self, item, *aliases):
        if item in self._seen:
            return
        self._seen.add(item)
        title = _norm(item.title)
        search = "\n".join(_norm(t) for t in (*item.path, item.key, item.plugin, *aliases) if t)
        self._entries.append((item, title, search))

    def candidates(self, words):
        """第一页沿用现有导航优先级，详细结果保留所有候选，包括同名字段。"""
        exact, cards, matches, groups = set(), set(), set(), []
        query = "".join(words)
        for name, names, headings, text, rows in self._plugins:
            if not all(w in text for w in words):
                continue
            groups.append(rows)
            matches.add(name)
            if query in names:
                exact.add(name)
            elif any(all(w in t for w in words) for t in headings):
                cards.add(name)
        return exact or cards or matches, groups

    def results(self, words, groups):
        query = "".join(words)
        ranked = [[], [], [], [], []]
        for rows in (self._entries, *groups):
            for item, title, search in rows:
                if title == query or item.key and item.key.casefold() == query:
                    rank = 0
                elif len(words) == 1:
                    if query not in search:
                        continue
                    rank = 1 if query in title else 3
                elif all(w in search for w in words):
                    rank = 2 if any(w in title for w in words) else 3
                else:
                    continue
                if not item.key and item.section == "auto" and (
                    query == item.plugin.casefold() or query == title
                ):
                    rank = 0
                elif rank == 3 and not item.key and item.section in ("about", "perms"):
                    rank = 4
                ranked[rank].append(item)
        return [row for bucket in ranked for row in bucket]
