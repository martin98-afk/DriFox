"""能力目录的只读倒排索引。只索引短元数据，查询时不加载工具定义或技能正文。"""

from __future__ import annotations

import math
import re
import unicodedata
from array import array
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable
from heapq import nlargest

from ..loaders._deferred_tools import IdleCache
from .capability_embeddings import DenseIndex, neighbors
from .capability_semantics import IntentIndex, coding_intent, encode

_WORD = re.compile(r"[\u3400-\u9fff]+|(?:(?![\u3400-\u9fff])[^\W_])+", re.UNICODE)
_ASCII_WORD = re.compile(r"[a-z0-9]+")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_STEPS = re.compile(
    r"[，,、。；;！!\n]+|然后|接着|之后再|再(?=[将把查搜写发生成导整汇转通运执读])|并且|同时|并(?=[将把查搜写发生成导整汇转通运执读])|\b(?:then|and then|and(?= (?:send|create|generate|run|write|read|summarize|post|notify)\b))\b",
    re.I,
)
_FILLER = re.compile(r"请帮我|帮我|我想要?|我需要|能不能|可不可以|请问|一下|请|把|将|的")
_STOP = frozenset(
    "a an and as at by can could for from help i in into me my of on please the this that it to with you".split()
)
# 同义词只扩展查询，不把翻译词写进所有文档。直接命中权重更高。
_CONCEPTS = (
    "查询 查找 搜索 检索 查阅 search lookup find query",
    "读取 打开 read open",
    "写入 保存 write save",
    "下载 download fetch",
    "文件 file files",
    "网页 网站 web website",
    "销售 sales",
    "库存 存货 inventory",
    "数据 data",
    "汇总 统计 summarize aggregate",
    "分析 analysis analyze",
    "报告 报表 report reports",
    "生成 创建 制作 create generate",
    "表格 电子表格 spreadsheet excel xlsx",
    "演示 幻灯 讲稿 文稿 ppt pptx slides presentation",
    "发送 推送 通知 send notify post",
    "邮件 邮箱 email mail",
    "消息 message messages",
    "团队 team",
    "日历 日程 calendar schedule",
    "工单 ticket tickets",
    "审查 评审 审核 review",
    "代码 code",
    "测试 test tests testing",
    "执行 运行 run execute",
    "连接 连接到 登录 登陆 connect login",
    "定义 definition definitions",
    "跳转 goto",
    "符号 symbol symbols",
    "转换 convert conversion",
    "发票 invoice invoices",
    "文档 document documents docx",
    "翻译 translate translation",
    "图像 图片 image images",
    "提醒 reminder remind",
    "钩子 hook hooks",
    "技能 skill skills",
    "代理 subagent agent",
)
_SYNONYMS = {word: group.split() for group in _CONCEPTS for word in group.split()}
_ACTIONS = frozenset("查询 读取 写入 下载 汇总 分析 生成 发送 审查 执行 跳转 转换 翻译 连接".split())


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().strip()


def _tokens(text: str):
    if text.isascii():
        # 工具名和别名多为 ASCII 标识符。按原规则先拆驼峰，再切分字母数字串。
        if not text.islower():
            text = _CAMEL.sub(" ", text).lower()
        for word in _ASCII_WORD.findall(text):
            if word not in _STOP:
                yield word
        return
    for word in _WORD.findall(_normalize(_CAMEL.sub(" ", text))):
        if "\u3400" <= word[0] <= "\u9fff":
            if len(word) == 1:
                yield word
            else:
                for i in range(len(word) - 1):
                    yield word[i : i + 2]
        elif word not in _STOP:
            yield word


def _description_weights(description: str, group: str) -> tuple[dict[str, int], int]:
    """说明中每个词至多贡献两次，多余次数仍算文长。分组单独累加。"""
    weights: dict[str, int] = {}
    repeats = 0
    for token in _tokens(description):
        freq = weights.get(token, 0)
        if freq < 2:
            weights[token] = freq + 1
        else:
            repeats += 1
    if group:
        for token in _tokens(group):
            weights[token] = weights.get(token, 0) + 1
    return weights, repeats


_OTHER_SERVER = re.compile(r"语言服务器|数据库|网页|mcp|lsp|redis|mysql|代理服务器|ftp|https?", re.I)


def remote_action(query: str) -> str:
    """区分远程登录、管理连接和在主机上执行。语言服务器、MCP 等不借用 SSH 意图。"""
    text = _normalize(query).replace("_", " ")
    explicit = re.search(r"(?<![a-z0-9])ssh(?![a-z0-9])", text)
    if not explicit:
        if _OTHER_SERVER.search(text):
            return ""
        if not (
            re.search(r"服务器|远程主机|远程机器|云主机|\bserver\b|\bremote host\b", text)
            and re.search(r"连接|连上|连下|连一下|登录|登陆|登上|远程连|\bconnect\b|\blog in\b", text)
        ):
            return ""
    if re.search(r"删除|移除|\b(?:remove|delete)\b", text):
        return "remove"
    if re.search(r"断开|关闭连接|\bdisconnect\b", text):
        return "disconnect"
    if re.search(r"列出|有哪些|连接列表|已保存|查看连接|\blist\b", text):
        return "list"
    if re.search(
        r"执行|命令|转发|传输|上传|下载|密钥|配置文件|公钥|隧道|\b(?:exec|forward|upload|download|keys?)\b", text
    ):
        return ""
    return "connect"


def _terms(query: str) -> dict[str, float]:
    tokens = list(dict.fromkeys(_tokens(_FILLER.sub(" ", query))))[:32]
    if "读写" in tokens:
        tokens.extend(("读取", "写入"))
    weighted = dict.fromkeys(tokens, 1.0)
    if action := remote_action(query):
        weighted.update(ssh=1.0)
        weighted.setdefault(action, 0.9)
    for token in tokens:
        for synonym in _SYNONYMS.get(token, ()):
            weighted.setdefault(synonym, 0.58)
    # 连续中文里的长词也能跨语言召回，避免只查相邻双字时漏掉英文名。
    for phrase, target in (
        ("语言服务器", "lsp"),
        ("拉取请求", "pull request"),
        ("子代理", "subagent"),
        ("子智能体", "subagent"),
    ):
        if phrase in query:
            for word in target.split():
                weighted.setdefault(word, 0.8)
    return weighted


def task_features(query: str) -> dict[str, int]:
    """反馈用稀疏向量。用途权重大于通用动作，未登录词保留，允许学习项目术语。"""
    tokens = list(dict.fromkeys(_tokens(_FILLER.sub(" ", query))))[:32]
    features = {"@" + axis: 5 for axis in encode(set(tokens), query)}
    if action := remote_action(query):
        features["@ssh-" + action] = 5
    if purpose := coding_intent(query):
        features["@coding-" + purpose] = 5
    for term in tokens:
        root = _SYNONYMS.get(term, (term,))[0]
        if root in _SYNONYMS:
            features[root] = 1 if root in _ACTIONS else 3
        elif len(term) > 1 and not term.isnumeric():
            features[term] = 1
    return features


class CapabilityIndex:
    """按名称、别名、分组和说明加权的 BM25。索引段可独立失效，统一计算词频和长度。"""

    def __init__(self, rows: Iterable[tuple[str, str, tuple[str, ...], str, str]]):
        self.keys: list[tuple[str, str]] = []
        self.routes: dict[str, list[tuple[str, str]]] = {}
        self.lengths = array("I")
        self.postings: dict[str, array] = {}
        self.dense = DenseIndex()
        self.intents_index = IntentIndex()
        self.total = 0
        self._unique_names = True
        # 同一批插件常共享分组和说明。只复用紧邻行的基础权重，名称、别名和意图仍按行计算。
        previous = None
        base: dict[str, int] = {}
        repeats = 0
        for kind, name, aliases, group, description in rows:
            metadata = (description[:512], group[:128])
            if metadata != previous:
                previous = metadata
                base, repeats = _description_weights(*metadata)
            weights = base.copy()
            for alias in aliases:
                if alias:
                    for token in dict.fromkeys(_tokens(alias[:160])):
                        weights[token] = weights.get(token, 0) + 4
                    weights["=" + _normalize(alias)] = 1
            for token in dict.fromkeys(_tokens(name)):
                weights[token] = weights.get(token, 0) + 7
            exact = "!" + _normalize(name)
            if exact in self.postings:
                self._unique_names = False
            weights[exact] = 1
            number = len(self.keys)
            text = " ".join((name, *filter(None, aliases), group, description))
            self.intents_index.add(number, weights.keys(), text)
            if self.dense.texts is not None:
                self.dense.texts.append((description.strip() or text)[:512])
            self.keys.append((kind, name))
            self.lengths.append(len(weights) + repeats)
            self.total += len(weights) + repeats
            offset = number << 8
            for term, freq in weights.items():
                posting = self.postings.get(term)
                if posting is None:
                    posting = self.postings[term] = array("Q")
                # 低 8 位存饱和词频，避免每个倒排项持有元组和两个 Python 整数。
                posting.append(offset | (freq if freq < 256 else 255))

        self.words = sorted(t for t in self.postings if t.isascii() and t.isalpha())

    @staticmethod
    def registry_rows(entries, routes=None):
        for entry in entries:
            if entry.name in ("tool_search", "tool_execute"):
                continue
            intent = (getattr(entry, "metadata", None) or {}).get("discovery_intent")
            if routes is not None and isinstance(intent, str) and intent:
                routes.setdefault(intent, []).append(("tool", entry.name))
            summary = entry.description or ""
            detail = entry.schema.get("function", {}).get("description") or ""
            # 注册表短描述常只写类别。补入用法首句，避免后面的其他工具引用干扰排序。
            description = summary
            if detail and detail != summary:
                description += " " + detail[:256].split("。", 1)[0].split("\n", 1)[0]
            # 新插件可声明领域用语。只用于检索，不放进调用别名或请求前缀。
            terms = (getattr(entry, "metadata", None) or {}).get("discovery_terms")
            if isinstance(terms, (tuple, list)):
                labels = " ".join(t[:48] for t in terms[:8] if isinstance(t, str))
                description = f"{labels} {description}"
            aliases = (entry.cn_name, *(entry.aliases or ()))
            yield "tool", entry.name, aliases, entry.group or "", description[:512]

    @staticmethod
    @IdleCache
    def local(read, version):
        """版本由注册表提供。只保留最新一代索引，不缓存角色、调用参数或查询结果。"""
        return CapabilityIndex.from_entries(read())

    @staticmethod
    @IdleCache
    def dynamic(rows):
        return CapabilityIndex(rows)

    @staticmethod
    def from_entries(entries):
        routes = {}
        index = CapabilityIndex(CapabilityIndex.registry_rows(entries, routes))
        index.routes = routes
        return index

    def phrase_names(self, query):
        """空格分开的完整英文工具名，例如 git status 对应 git_status。"""
        exact = _normalize(query)
        if " " in exact and exact.isascii():
            for packed in self.postings.get("!" + "_".join(exact.split()), ()):
                yield self.keys[packed >> 8]

    @staticmethod
    def purposes(query):
        return encode(set(_tokens(query)), query)

    @staticmethod
    def intents(queries: list[str]) -> list[str]:
        steps = (s.strip() for query in queries for s in _STEPS.split(query))
        return list(dict.fromkeys(step for step in steps if step))

    def _prefix(self, term: str):
        if term.isascii() and term.isalpha() and len(term) >= 3:
            start = bisect_left(self.words, term)
            for word in self.words[start : start + 24]:
                if not word.startswith(term):
                    break
                yield word

    def specific(self, query: str, *, use_dense=True):
        """首轮找领域词命中，按倒排表长度限流。通用动作、数字或孤立双字不够。"""
        scores: defaultdict[tuple[str, str], float] = defaultdict(float)
        terms = _terms(query)
        excluded = {
            "当前",
            "实时",
            "状态",
            "结果",
            "内容",
            "信息",
            "获取",
            "查看",
            "完成",
            "处理",
            "更新",
            "修改",
            "删除",
            "新增",
            "新建",
            "提交",
            "同步",
            "安装",
            "启动",
            "关闭",
            "部署",
            "上传",
            "导出",
            "发布",
            "工具",
            "使用",
            "返回",
            "列出",
            "最新",
            "get",
            "show",
            "latest",
            "current",
            "status",
            "list",
            "update",
            "modify",
            "delete",
            "submit",
            "sync",
            "install",
            "start",
            "close",
            "deploy",
            "upload",
            "export",
            "publish",
        }
        for term, weight in terms.items():
            root = _SYNONYMS.get(term, (term,))[0]
            if root in _ACTIONS or term in excluded or len(term) < 2 or term.isdecimal():
                continue
            hits = self.postings.get(term, ())
            if len(hits) > 256:
                continue
            for packed in hits:
                strong = (packed & 255) >= 4 or len(term) >= 5
                scores[self.keys[packed >> 8]] += (2 if strong else 1) * weight
        for word in re.findall(r"[a-z0-9_-]{3,64}", _normalize(query))[:12]:
            for prefix in ("!", "="):
                for packed in self.postings.get(prefix + word, ())[:32]:
                    scores[self.keys[packed >> 8]] += 12
        if use_dense and (self.dense.texts is not None or self.dense.matrix is not None):
            for key, similarity in neighbors(query, (self,)).items():
                if similarity >= 0.68:
                    scores[key] += 3 * similarity
        return [key for key in nlargest(32, scores, key=scores.__getitem__) if scores[key] >= 2]

    def expanded(self, query: str):
        """空结果时尝试拆词、合并分隔符和单词拼写近邻，限制每段索引的工作量。"""
        from difflib import get_close_matches

        words = list(dict.fromkeys(_tokens(query)))[:12]
        compact = re.sub(r"(?<=[\u3400-\u9fff])[\s_-]+(?=[\u3400-\u9fff])", "", query)
        yield from self.specific(compact, use_dense=False)
        for word in words:
            if word.isascii() and word.isalpha() and 6 <= len(word) <= 48 and word not in self.postings:
                start = bisect_left(self.words, word)
                for close in get_close_matches(word, self.words[max(0, start - 48) : start + 48], n=2, cutoff=0.82):
                    if close not in _SYNONYMS:
                        yield from self.specific(close, use_dense=False)

    @staticmethod
    def _required_keys(segments, groups, required):
        """AND 查询只需给最稀有必选词组的候选打分。保留所有同义词和前缀的并集。"""
        smallest = None
        bound = 257
        while required:
            bit = required & -required
            required ^= bit
            postings = [
                segment.postings[term]
                for term, mask in groups.items()
                if mask & bit
                for segment in segments
                if term in segment.postings
            ]
            size = sum(map(len, postings))
            if size < bound:
                bound = size
                smallest = bit
        if smallest is None:
            return None
        return {
            segment.keys[packed >> 8]
            for term, mask in groups.items()
            if mask & smallest
            for segment in segments
            for packed in segment.postings.get(term, ())
        }

    def _positions(self, keys):
        # 同名跨来源时用 (kind, name) 复核，按目录原序取交集以保持并列排名。
        return sorted(
            packed >> 8
            for key in keys
            for packed in self.postings.get("!" + _normalize(key[1]), ())
            if self.keys[packed >> 8] == key
        )

    @staticmethod
    def _intersect(postings, positions):
        start = 0
        for index in positions:
            start = bisect_left(postings, index << 8, start)
            if start == len(postings):
                break
            if postings[start] >> 8 == index:
                yield postings[start]

    def rank(
        self, query: str, other: CapabilityIndex, *, strict=False, feedback=None, use_dense=True, relevance=None
    ) -> list[tuple[str, str]]:
        """合并两个索引段。相同分值保持目录顺序，避免分页时同分项漂移。"""
        segments = (self, other)
        total = sum(len(segment.keys) for segment in segments)
        if not total:
            return []
        average = sum(segment.total for segment in segments) / total
        terms = _terms(query)
        exact = _normalize(query)
        groups = {}
        # search 短关键词保留空格 AND 语义，discover 允许自然语言部分命中。
        words = query.split()
        if strict and 1 < len(words) <= 3:
            for i, word in enumerate(words):
                for term in _terms(word):
                    groups[term] = groups.get(term, 0) | (1 << i)
        roots = {term: _SYNONYMS.get(term, (term,))[0] for term in terms}
        for term in tuple(terms):
            if terms[term] != 1.0:
                continue
            for segment in segments:
                for word in segment._prefix(term):
                    terms.setdefault(word, 0.65)
                    roots.setdefault(word, roots[term])
                    if groups:
                        groups[word] = groups.get(word, 0) | groups.get(term, 0)
        required = 0
        for bit in groups.values():
            required |= bit
        # 小目录直接顺序扫描。大目录按需定位稀疏候选，文档频率仍用全表计算。
        candidates = self._required_keys(segments, groups, required) if required and total >= 512 else None
        positions = {}
        coverage = {}
        scores: dict[tuple[str, str], float] = {}
        # 同一个概念的中英文、别名和前缀只取最高分，避免双语描述重复加分。
        concepts = {}
        for term, weight in terms.items():
            concepts.setdefault(roots[term], []).append((term, weight))
        # 能识别任务对象时，通用动作只用于加分，避免「查询发票」召回所有查询工具。
        focused = not strict and any(root in _SYNONYMS and root not in _ACTIONS for root in concepts)
        for root in sorted(concepts, key=_ACTIONS.__contains__):
            variants = concepts[root]
            rerank = focused and root in _ACTIONS
            if rerank and not scores:
                break
            if rerank and len(scores) <= 256:
                # 聚焦查询的动作只重排已有对象，不能引入新候选。
                candidates = scores
            best = {}
            for term, weight in variants:
                df = sum(len(segment.postings.get(term, ())) for segment in segments)
                # 目录中几乎所有能力共享的动作没有区分度，跳过超长倒排表。
                if not df or (rerank and df >= 0.9 * total):
                    continue
                idf = math.log1p((total - df + 0.5) / (df + 0.5))
                # 批量注册的同类工具常有相同词频和文长。仅复用本词上一项的基础分。
                last_tf = last_length = -1
                base_score = 0.0
                for segment in segments:
                    postings = segment.postings.get(term, ())
                    if not postings:
                        continue
                    # 首个概念直接接管 best。后续无同义变体且只命中一个无重名目录时，
                    # 每项只打分一次，直接累加，省去第二份大表和遍历。其余情况仍按概念取最大值。
                    direct = bool(scores) and len(variants) == 1 and len(postings) == df and segment._unique_names
                    if candidates is not None and len(postings) > max(256, 16 * len(candidates)):
                        if segment not in positions:
                            positions[segment] = segment._positions(candidates)
                        postings = self._intersect(postings, positions[segment])
                    for packed in postings:
                        index, tf = packed >> 8, packed & 255
                        key = segment.keys[index]
                        if rerank and key not in scores:
                            continue
                        if required:
                            coverage[key] = coverage.get(key, 0) | groups.get(term, 0)
                        length = segment.lengths[index]
                        if tf != last_tf or length != last_length:
                            norm = 1.2 * (0.4 + 0.6 * length / average)
                            base_score = weight * idf * tf * 2.2 / (tf + norm)
                            last_tf, last_length = tf, length
                        score = base_score * 1.5 if term == key[1] else base_score
                        if direct:
                            scores[key] = scores.get(key, 0.0) + score
                        elif score > best.get(key, 0):
                            best[key] = score
            if not scores:
                scores = best
            else:
                for key, score in best.items():
                    scores[key] = scores.get(key, 0.0) + score
        if required:
            scores = {key: value for key, value in scores.items() if coverage.get(key) == required}
        # 精确名称和别名最后处理，经验和语义均不能替换模型显式指定的目标。
        if not strict:
            vector = self.purposes(query)
            dense = neighbors(query, segments) if use_dense else {}
            scale = max(scores.values(), default=1.0) if vector or dense else 1.0
            strong = max(dense.values(), default=0.0) * 0.78
            for key, similarity in dense.items():
                # 明确对象的请求不能仅因通用动作相似就补入弱候选。
                if similarity < strong or (focused and key not in scores and similarity < 0.64):
                    continue
                scores[key] = scores.get(key, 0.0) + scale * 1.6 * similarity**2
            if vector:
                for segment in segments:
                    for index, cosine in segment.intents_index.similar(vector):
                        if cosine >= 0.35:
                            key = segment.keys[index]
                            scores[key] = scores.get(key, 0.0) + scale * 1.15 * cosine
        # 同一系列的建立、列出、断开和删除描述高度相似，优先使用名称中的实际动作。
        if action := remote_action(query):
            scale = max(scores.values(), default=1.0)
            for key in list(scores):
                parts = set(_tokens(key[1]))
                if "ssh" not in parts:
                    continue
                if action == "connect" and parts & {"remove", "delete", "disconnect", "close"}:
                    del scores[key]
                elif action in parts:
                    scores[key] += scale * 3
                elif action == "connect" and "list" in parts and parts & {"connections", "hosts", "profiles"}:
                    scores[key] += scale * 2
        # 短关键词 AND 仅当整句就是一个操作时才能补入候选，例如 git status。
        if self.routes and (intent := coding_intent(query, complete=bool(required))):
            # 用途证据优先于描述中的泛词，仍保留显式名称、别名和反馈的优先级。
            scale = max(scores.values(), default=1.0)
            for key in self.routes.get(intent, ()):
                scores[key] = scores.get(key, 0.0) + scale * 2
        if relevance is not None:
            relevance.update(scores)
        if feedback:
            scale = max(scores.values(), default=1.0)
            for key, adjustment in feedback.items():
                if key in scores:
                    scores[key] *= 1 + adjustment
                elif not strict and adjustment > 0:
                    scores[key] = scale * adjustment
        if _OTHER_SERVER.search(query) and "ssh" not in exact:
            scores = {key: value for key, value in scores.items() if "ssh" not in key[1].lower().split("_")}
        for segment in segments:
            for key in segment.phrase_names(exact):
                scores[key] = scores.get(key, 0.0) + 10_000
            for prefix, boost in (("!", 1_000_000), ("=", 100_000)):
                for packed in segment.postings.get(prefix + exact, ()):
                    key = segment.keys[packed >> 8]
                    scores[key] = scores.get(key, 0.0) + boost
                    if relevance is not None:
                        relevance[key] = scores[key]
        return sorted(scores, key=scores.__getitem__, reverse=True)
