# -*- coding: utf-8 -*-
"""store.py — 全局记忆视图、项目记忆与执行日志的文件存储。

布局（每助手一套）：
  全局记忆  <app_data>/assistant_hub/<aid>/MEMORY.md        跨项目；模型可读写
  记忆分区  <app_data>/assistant_hub/<aid>/memory_sections.json  全局记忆的分区定义
  项目记忆  {workdir}/.drifox/memory/<aid>/
            ├── YYYY-MM-DD.md   每日工作日志（append-only）
            └── MEMORY.md       项目长期笔记

并发：单实例架构（single_instance 保证），进程级 per-path 锁足够；
读容错返回空串，写用原子替换（tmp + os.replace）防半写。
本模块不 import 主程序，可被 hook 环境独立加载。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from collections import OrderedDict
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional
from weakref import WeakValueDictionary

# 项目记忆目录名（工作目录内）
PROJECT_DIR_NAME = ".drifox"
MEMORY_SUBDIR = "memory"
GLOBAL_MEMORY_FILE = "MEMORY.md"
PROJECT_MEMORY_FILE = "MEMORY.md"
# 已蒸馏日志后缀：YYYY-MM-DD.md → YYYY-MM-DD.distilled.md（内容保留可查，蒸馏/门禁时忽略）
DISTILLED_SUFFIX = ".distilled"

# ── 快照（覆盖写前的历史版本，集中存助手目录，随 云同步走）──────
SNAPSHOT_DIR_NAME = "memory_snapshots"
SNAPSHOT_KEEP = 10
WORKDIR_STATE_FILE = "workdir_state.json"
# 全局记忆分区定义（用户可编辑；空 schema = 自由格式，行为与改造前一致）
MEMORY_SECTIONS_FILE = "memory_sections.json"
# schema 版本：1=纯知识分区（旧）；2=分区带 tone（理性/感性）。
# v1 升级时只补「身份定位」一个区（本设计的核心新增），其他区用户删就删。
SECTIONS_SCHEMA_VERSION = 2

# 分区基调：理性区装「下次少犯错」的知识，感性区装「下次更像个人」的理解。
# 两类分区共享全局上限但各自有配额池，见 section_quotas()。
TONE_RATIONAL = "rational"
TONE_EMOTIONAL = "emotional"
TONE_DEFAULT = TONE_RATIONAL
TONES = (TONE_RATIONAL, TONE_EMOTIONAL)

# 感性占比（滑轨）：0~100 全开。之前收在 10~70 是为了防呆，代价是轨道两端
# 出现灰区，条长与百分比对不上（用户看到「理性 70%」但蓝条只占三成）。
# 表达直接比防呆重要：极端值只在标签上提示，不挡拖动。
TONE_RATIO_MIN = 0
TONE_RATIO_MAX = 100
TONE_RATIO_DEFAULT = 30

# 默认分区：理性 2 区（知识）+ 感性 2 区（理解）。上限仍守 4 个，
# 归类判定只在「理性/感性」二选一 + 同侧区内归属，不确定性可控。
# hint 会被 UI 单行显示，主句控制在 12 字内；完整规则用 detail（悬停提示 + 注入 prompt）。
DEFAULT_SECTIONS = (
    {
        "name": "工程方法论",
        "hint": "做事顺序与验证方法",
        "tone": TONE_RATIONAL,
        "detail": "做事的顺序、验证与判定方法、质量纪律。写「怎么判断改对了」，不写具体工具行为",
    },
    {
        "name": "工具与环境",
        "hint": "工具平台的客观坑",
        "tone": TONE_RATIONAL,
        "detail": "工具/平台/框架/命令的客观坑与修法，谁用都会撞上。写工具自身行为，不写本项目业务规则",
    },
    {
        "name": "用户偏好",
        "hint": "他是个什么样的人",
        "tone": TONE_EMOTIONAL,
        "detail": "对这个人的稳定理解：他怎么想事、在意什么、什么让他不耐烦、他的品味与雷区。"
        "用户亲口提的硬性要求必须保留并补一句背后的原因（例：他要中文，因为他用中文思考），"
        "但别只停在「他要求了什么」。换一个项目仍然成立",
    },
    {
        "name": "身份定位",
        "hint": "我是谁、我们的关系",
        "tone": TONE_EMOTIONAL,
        "detail": "对自身位置的理解：我是谁、我和这个人是什么关系、我该以什么姿态出现、"
        "我在哪些事上会犯什么错。不依赖用户指令，自己决定自己是谁",
    },
)

# 旧默认 detail：内容一字未改的区（用户没自定义过）在 v1→v2 迁移时跟着升级，
# 防止旧文案把新语义按死（典型：「用户偏好」旧文案只说「他要求了什么」）。
_LEGACY_DETAILS = {
    "用户偏好": "用户亲口提的长期要求、表达习惯、明确禁止事项。与具体项目无关的都放这里",
}

# 默认分区名的 tone 速查（旧文件无 tone 字段时按名补齐）
_DEFAULT_TONE_BY_NAME = {str(s["name"]): str(s["tone"]) for s in DEFAULT_SECTIONS}

def normalize_tone(v) -> str:
    """tone 容错：非法值一律回落 rational。"""
    t = str(v or "").strip().lower()
    return t if t in TONES else TONE_DEFAULT

def tone_of(section: Dict[str, str]) -> str:
    """分区基调：优先显式字段，缺失按默认表同名补齐，再回落 rational。"""
    raw = str((section or {}).get("tone") or "").strip().lower()
    if raw in TONES:
        return raw
    name = str((section or {}).get("name") or "")
    return _DEFAULT_TONE_BY_NAME.get(name, TONE_DEFAULT)

def clamp_tone_ratio(v) -> int:
    """感性占比收敛到 [MIN, MAX]；非法值取默认。"""
    try:
        n = int(v)
    except (TypeError, ValueError):
        return TONE_RATIO_DEFAULT
    return max(TONE_RATIO_MIN, min(TONE_RATIO_MAX, n))

def section_quotas(
    sections: List[Dict[str, str]],
    tone_ratio: int = TONE_RATIO_DEFAULT,
    total: Optional[int] = None,
) -> Dict[str, int]:
    """按 tone 分组分配全局记忆配额（同侧平分，余数给最后一个区）。

    同侧平分而非按区加权：不均匀意味着用户该合并条目，而不是让某一区无限膨胀。
    无分区的区名不进结果；空 schema 返回 {}。total 缺省取 GLOBAL_MEMORY_MAX_CHARS
    （模块常量定义在本函数之后，不能写在默认参数里）。
    """
    total = GLOBAL_MEMORY_MAX_CHARS if total is None else int(total)

    names = {
        TONE_RATIONAL: [str(s.get("name") or "") for s in (sections or []) if str(s.get("name") or "").strip() and tone_of(s) == TONE_RATIONAL],
        TONE_EMOTIONAL: [str(s.get("name") or "") for s in (sections or []) if str(s.get("name") or "").strip() and tone_of(s) == TONE_EMOTIONAL],
    }
    emo_pool = total * clamp_tone_ratio(tone_ratio) // 100
    pools = {TONE_RATIONAL: total - emo_pool, TONE_EMOTIONAL: emo_pool}
    out: Dict[str, int] = {}
    for tone, pool in pools.items():
        group = names[tone]
        if not group:
            continue
        each = pool // len(group)
        for i, name in enumerate(group):
            out[name] = each if i < len(group) - 1 else pool - each * (len(group) - 1)
    return out

_SNAP_NAME_RE = re.compile(r"^\d{8}-\d{6}\.md$")

# 注入相关内容量（manager/prompts 使用）
DISTILL_BATCH = 7  # 一批最多处理七个有日志的日期
DAILY_LOOKBACK = 7  # 注入的近期日志条数
STALE_DAILY_DAYS = 30  # 超期未蒸馏阈值（天）
GLOBAL_MEMORY_MAX_CHARS = 4000
PROJECT_MEMORY_MAX_CHARS = 3000
# 单条工作日志正文上限（摘要另计）。日志是索引不是报告，超限直接拒写逼模型压缩
DAILY_ENTRY_MAX_CHARS = 400
# 整体替换收缩检查：现有内容达到 SHRINK_CHECK_MIN_CHARS 且新内容 < 现有*SHRINK_RATIO
# 视为大幅精简，需模型显式 consolidate=true（防「记一条覆盖全部」事故，2026-10-23）
SHRINK_CHECK_MIN_CHARS = 200
SHRINK_RATIO = 0.4

_locks = WeakValueDictionary()  # 没有读写者或等待者后，释放该日期的路径和锁。
_locks_guard = threading.Lock()


def _lock_for(path: Path) -> threading.Lock:
    key = os.path.normcase(os.path.abspath(path))
    with _locks_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _locks[key] = lock
        return lock


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# 工作日志条目前缀的合法等级（对齐 loguru 命名）
_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR"}


def is_date_name(stem: str) -> bool:
    """文件名是否标准日期（YYYY-MM-DD）；同时是 date 参数的穿越防线。"""
    if not _DATE_RE.fullmatch(stem):
        return False
    try:
        datetime.fromisoformat(stem)
        return True
    except ValueError:
        return False


def parse_daily_stem(stem: str) -> Optional[tuple]:
    """日志文件 stem → (date, distilled)；非日志文件返回 None。

    识别两种形态：`YYYY-MM-DD`（未蒸馏）与 `YYYY-MM-DD.distilled`（已蒸馏）。
    """
    if is_date_name(stem):
        return stem, False
    if stem.endswith(DISTILLED_SUFFIX) and is_date_name(stem[: -len(DISTILLED_SUFFIX)]):
        return stem[: -len(DISTILLED_SUFFIX)], True
    return None


# ── 路径 ─────────────────────────────────────────────────


def global_memory_path(aid_dir: Path) -> Path:
    """全局记忆文件路径（<助手目录>/MEMORY.md）。"""
    return Path(aid_dir) / GLOBAL_MEMORY_FILE


def sections_path(aid_dir: Path) -> Path:
    """全局记忆分区定义路径（<助手目录>/memory_sections.json）。"""
    return Path(aid_dir) / MEMORY_SECTIONS_FILE


def project_dir(workdir: str | Path, aid: str) -> Path:
    """项目记忆目录（{workdir}/.drifox/memory/<aid>）。"""
    return Path(workdir) / PROJECT_DIR_NAME / MEMORY_SUBDIR / aid


def project_memory_path(workdir: str | Path, aid: str) -> Path:
    return project_dir(workdir, aid) / PROJECT_MEMORY_FILE


def daily_path(workdir: str | Path, aid: str, date: str = "") -> Path:
    """当日日志文件路径；date 缺省今天（YYYY-MM-DD）。

    date 必须是标准日期格式：它会被拼进文件名，而 memory_write 是
    danger=safe 工具（不弹审批），不校验就是沙箱穿越向量。
    """
    d = date or datetime.now().strftime("%Y-%m-%d")
    if not is_date_name(d):
        raise ValueError(f"非法日志日期: {d!r}（须为 YYYY-MM-DD）")
    return project_dir(workdir, aid) / f"{d}.md"


def today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def distilled_daily_path(path: Path) -> Path:
    """未蒸馏日志路径 → 已蒸馏路径（YYYY-MM-DD.md → YYYY-MM-DD.distilled.md）。"""
    return Path(path).parent / (Path(path).stem + DISTILLED_SUFFIX + Path(path).suffix)


# ── 读 ───────────────────────────────────────────────────


def read_text(path: Path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except Exception:
        return ""


def read_global_memory(aid_dir: Path) -> str:
    return read_text(global_memory_path(aid_dir))


# ── 全局记忆分区（用户可编辑 schema；空 = 自由格式）────────────
#
# 文件结构约定（分区非空时才强制）：
#   [可选总述]            顶部一段，允许文字，禁 "- " 条目行
#   ## 分区名             独占一行，名必须 ∈ schema
#   - 条目                块内只允许 "- " 条目，禁 "#" 开头行
# 分区名的歧义防线：只认行首正好 "## " 的标题行，条目内容里的 ## 因带 "- " 前缀天然不冲突。


def load_sections(aid_dir: Path) -> List[Dict[str, str]]:
    """读分区定义：[{"name","hint"}]；文件缺失/损坏返回 []（= 自由格式）。"""
    raw = read_text(sections_path(aid_dir))
    if not raw.strip():
        return []
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return []
    items = data.get("sections") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    out: List[Dict[str, str]] = []
    seen: set = set()
    for it in items:
        if not isinstance(it, dict):
            continue
        name = str(it.get("name") or "").strip()
        if not name or name in seen:
            continue
        # 分区名会被拼进 "## " 标题，含换行/井号会破坏解析结构
        if "\n" in name or "\r" in name or name.startswith("#"):
            continue
        seen.add(name)
        out.append(
            {
                "name": name,
                "hint": str(it.get("hint") or "").strip(),
                "detail": str(it.get("detail") or "").strip(),
                # 旧文件无 tone：按默认表同名补齐，自定义区回落 rational
                "tone": tone_of({"name": name, "tone": str(it.get("tone") or "")}),
            }
        )
    return out


def save_sections(aid_dir: Path, sections: List[Dict[str, str]]) -> Dict:
    """写分区定义（原子替换）。返回 {ok} 或 {ok: False, error}。"""
    clean: List[Dict[str, str]] = []
    seen: set = set()
    for it in sections or []:
        name = str((it or {}).get("name") or "").strip()
        if not name:
            continue
        if "\n" in name or "\r" in name or name.startswith("#"):
            return {"ok": False, "error": f"非法分区名: {name!r}"}
        if name in seen:
            return {"ok": False, "error": f"分区名重复: {name}"}
        seen.add(name)
        clean.append(
            {
                "name": name,
                "hint": str((it or {}).get("hint") or "").strip(),
                "detail": str((it or {}).get("detail") or "").strip(),
                "tone": normalize_tone((it or {}).get("tone")),
            }
        )
    p = sections_path(aid_dir)
    with _lock_for(p):
        _atomic_write(
            p,
            json.dumps(
                {"version": SECTIONS_SCHEMA_VERSION, "sections": clean},
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
        )
    return {"ok": True, "count": len(clean)}


def section_names(sections: List[Dict[str, str]]) -> List[str]:
    return [str(s.get("name") or "") for s in (sections or []) if (s.get("name") or "").strip()]


def default_sections() -> List[Dict[str, str]]:
    """默认分区副本（深拷贝，防调用方改到常量）。"""
    return [dict(s) for s in DEFAULT_SECTIONS]


def ensure_default_sections(aid_dir: Path) -> List[Dict[str, str]]:
    """读分区定义；文件**不存在**时落盘默认分区并返回它。

    与 load_sections 的区别：load 的 [] 同时表示「文件缺失」和「用户清空了所有分区」。
    本函数只在文件缺失时初始化 —— 用户手动删光所有分区（文件仍在、sections 为空数组）
    是要自由格式，不能被重新塞回默认值（否则删不掉）。

    附带 v1→v2 迁移：旧文件（无 tone、无身份定位区）在首次读取时补上「身份定位」
    并升版号，之后用户再删就不再补（版本已到手）。
    """
    p = sections_path(aid_dir)
    if p.exists():
        sections = load_sections(aid_dir)
        if not sections:
            return sections
        if _read_sections_version(p) < SECTIONS_SCHEMA_VERSION:
            names = {str(s.get("name") or "") for s in sections}
            by_name = {str(d["name"]): d for d in DEFAULT_SECTIONS}
            for s in sections:
                # 未自定义过的旧区：文案跟默认一起升级（保留用户改过的内容）
                legacy = _LEGACY_DETAILS.get(str(s.get("name") or ""))
                d = by_name.get(str(s.get("name") or ""))
                if d is not None and legacy and str(s.get("detail") or "").strip() == legacy:
                    s["detail"] = str(d["detail"])
                    s["hint"] = str(d["hint"])
            for d in DEFAULT_SECTIONS:
                if str(d["name"]) == "身份定位" and str(d["name"]) not in names:
                    sections.append(dict(d))
            save_sections(aid_dir, sections)
        return sections
    sections = default_sections()
    save_sections(aid_dir, sections)
    return sections

def _read_sections_version(p: Path) -> int:
    """读分区文件 schema 版本；缺失/损坏按 1 处理（触发迁移）。"""
    try:
        data = json.loads(read_text(p) or "{}")
        return int((data or {}).get("version") or 1)
    except (ValueError, TypeError, AttributeError):
        return 1


def sections_prompt_text(
    sections: List[Dict[str, str]],
    quotas: Dict[str, int] | None = None,
) -> str:
    """分区清单的 prompt 文本（注入说明书/蒸馏指令共用）；空 schema 返回空串。

    优先用 detail（完整归类规则），无则回落 hint：模型需能判边界，不能只有短标签。
    quotas 非空时每个区尾附字符配额（供模型判断该压还是该搬）。
    """
    lines = []
    for s in sections or []:
        name = s.get("name")
        text = str(s.get("detail") or s.get("hint") or "").strip()
        line = f"- {name}：{text}" if text else f"- {name}"
        tone = tone_of(s)
        line += f"（{'感性' if tone == TONE_EMOTIONAL else '理性'}区"
        if quotas and name in quotas:
            line += f"，配额 {quotas[name]} 字符"
        line += "）"
        lines.append(line)
    return "\n".join(lines)


def section_skeleton(sections: List[Dict[str, str]]) -> str:
    """分区骨架（校验失败时回传，模型照填也能通过）。"""
    return "\n\n".join(f"## {s.get('name')}\n- " for s in (sections or []) if (s.get("name") or "").strip())

def section_usage(
    text: str,
    quotas: Dict[str, int] | None,
) -> List[Dict[str, int | str]]:
    """统计各分区块实际字符数，只返回超配额的分区（按超出量降序）。

    注入时据此给模型点名的 ACTION：配额不落到实际内容上就只是纸面数字。
    """
    if not quotas:
        return []
    out: List[Dict[str, int | str]] = []
    for b in parse_section_blocks(text).get("blocks") or []:
        name = str(b.get("name") or "")
        quota = int(quotas.get(name) or 0)
        if not quota:
            continue
        chars = len("\n".join(b.get("lines") or []))
        if chars > quota:
            out.append({"name": name, "chars": chars, "quota": quota, "over": chars - quota})
    out.sort(key=lambda x: -int(x.get("over") or 0))
    return out

def section_block_text(text: str, name: str) -> str:
    """取某个分区的原文块（含 "## 名称" 行）；分区不存在返回空串，存在但空返回标题+占位。

    卡片点开看内容用：只给这一区的条目，不让用户在大全文里找。
    """
    target = str(name or "")
    if not target:
        return ""
    for b in parse_section_blocks(text or "").get("blocks") or []:
        if str(b.get("name") or "") != target:
            continue
        lines = [str(x) for x in (b.get("lines") or []) if str(x).strip()]
        body = "\n".join(lines)
        return f"## {target}\n{body}" if body else f"## {target}\n（这个分区还没有内容）"
    return ""

def section_entries(text: str, section: str) -> List[Dict]:
    """某区的逐条账目：[{index, chars, preview}]，index 从 1 起。

    用于「超限时告诉模型删哪一条」：模型对整篇字数不敏感，对「删第 3 条（180 字）」
    这类具体动作才有把握一次做对。
    """
    target = str(section or "")
    for b in parse_section_blocks(text or "").get("blocks") or []:
        if str(b.get("name") or "") != target:
            continue
        out: List[Dict] = []
        for raw in b.get("lines") or []:
            s = str(raw).strip()
            if not s.startswith("-"):
                continue
            body = s.lstrip("-").strip()
            out.append({"index": len(out) + 1, "chars": len(body), "preview": body[:24]})
        return out
    return []

def delete_section_entry(text: str, section: str, index: int) -> Dict:
    """删除某区第 index 条（1 起），返回 {ok, content, removed} 或 {ok:False, error, count}。

    只动目标行，不重写整篇：让「腾空间」变成一次可预测的小操作。
    """
    target = str(section or "")
    try:
        idx = int(index)
    except (TypeError, ValueError):
        return {"ok": False, "error": "bad_index", "count": 0}
    if idx < 1:
        return {"ok": False, "error": "bad_index", "count": 0}
    lines = str(text or "").splitlines()
    in_block = False
    count = 0
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("## "):
            in_block = stripped[3:].strip() == target
            continue
        if in_block and stripped.startswith("-"):
            count += 1
            if count == idx:
                removed = stripped
                del lines[i]
                return {"ok": True, "content": "\n".join(lines), "removed": removed}
    return {"ok": False, "error": "out_of_range", "count": count}


def parse_section_blocks(text: str) -> Dict:
    """把 MEMORY.md 原文按 "## " 切块。

    Returns:
        {"preamble": str, "blocks": [{"name","lines"}], "block_headers": [{"section","line"}]}
        blocks[].lines 只含非空行（分区内是条目流，空行不承载信息）。
        block_headers 记录块内出现的 "#" 开头行（小节标题，`##`/`###`/`#` 都算违规）。
    """
    preamble_lines: List[str] = []
    blocks: List[Dict] = []
    block_headers: List[Dict] = []
    cur: Optional[Dict] = None
    for idx, line in enumerate((text or "").splitlines(), start=1):
        stripped = line.rstrip()
        if stripped.startswith("## "):
            cur = {"name": stripped[3:].strip(), "lines": [], "start": idx}
            blocks.append(cur)
            continue
        if cur is None:
            preamble_lines.append(stripped)
            continue
        if stripped.startswith("#"):
            block_headers.append({"section": cur["name"], "line": stripped.strip(), "line_no": idx})
            continue
        if stripped.strip():
            cur["lines"].append(stripped)
    return {"preamble": "\n".join(preamble_lines).strip(), "blocks": blocks, "block_headers": block_headers}


def validate_global_sections(text: str, sections: List[Dict[str, str]]) -> Dict:
    """校验全局记忆是否符合分区 schema。

    空 schema 直接通过（自由格式）。校验通过返回 {"ok": True, "parsed": ...}；
    失败返回 {"ok": False, "error": "section_invalid", 诊断字段...}，诊断里带
    skeleton 与逐条 preview，模型无需回读全文即可修。
    """
    parsed = parse_section_blocks(text)
    if not sections:
        return {"ok": True, "parsed": parsed}
    names = section_names(sections)
    valid = set(names)
    diag: Dict = {"ok": False, "error": "section_invalid", "sections": names}

    unknown: List[Dict] = []
    for blk in parsed["blocks"]:
        if blk["name"] in valid:
            continue
        bullets = [ln.strip() for ln in blk["lines"] if ln.strip().startswith("- ")]
        unknown.append(
            {
                "title": blk["name"],
                "line_no": blk["start"],
                "count": len(bullets),
                "preview": [b[:80] for b in bullets[:5]],
            }
        )

    preamble_bullets = [ln.strip() for ln in parsed["preamble"].splitlines() if ln.strip().startswith("- ")]

    counts = {n: 0 for n in names}
    for blk in parsed["blocks"]:
        if blk["name"] in valid:
            counts[blk["name"]] += sum(1 for ln in blk["lines"] if ln.strip().startswith("- "))

    total_bullets = sum(counts.values()) + sum(int(u["count"]) for u in unknown)

    if unknown:
        diag["reason"] = "存在清单外的 ## 标题（孤儿分区）"
        diag["unknown_titles"] = unknown
    if parsed["block_headers"]:
        diag.setdefault("reason", "分区块内出现 # 开头行")
        diag["header_in_block"] = parsed["block_headers"]
    if preamble_bullets:
        diag.setdefault("reason", "总述区出现 - 条目行")
        diag["preamble_bullets"] = len(preamble_bullets)
    raw = (text or "").strip()
    has_block = bool(parsed["blocks"])
    if raw and total_bullets == 0 and not has_block:
        # 纯散文团：既无分区标题也无条目，结构无法校验（全删条目但保留 ## 头是合法兜底出口）
        diag.setdefault("reason", "全文没有任何 - 条目")
        diag["empty_entries"] = True

    if diag.get("reason"):
        diag["counts"] = counts
        diag["skeleton"] = section_skeleton(sections)
        diag["hint"] = (
            "按当前分区清单重排：每条内容必须落在某个 ## 分区下并以 - 开头；"
            "孤儿标题下的条目重新分配到最匹配的分区，归属不了的直接删除；"
            "块内 # 小节改为 - 条目或并入上级；总述区不放 - 条目。"
        )
        return diag
    return {"ok": True, "parsed": parsed}


def insert_into_section(text: str, section: str, body: str) -> str:
    """把一条内容插入指定分区块末尾；块不存在则按 schema 外顺序追加到文件末尾。

    只保证落进正确分区，不重排既有内容（最小改动，保持人在看文件时的熟悉顺序）。
    未给 section 或 schema 为空时退化为末尾追加。
    """
    entry = (body or "").strip()
    if not entry:
        return text or ""
    lines = (text or "").rstrip("\n").splitlines()
    if not section:
        lines += ["", entry]
        return "\n".join(lines) + "\n"
    start = None
    for i, ln in enumerate(lines):
        if ln.rstrip().startswith("## ") and ln.rstrip()[3:].strip() == section:
            start = i
            break
    if start is None:
        lines += ["", f"## {section}", entry]
        return "\n".join(lines) + "\n"
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j].rstrip().startswith("## "):
            end = j
            break
    insert_at = end
    for j in range(end - 1, start, -1):
        if lines[j].strip():
            insert_at = j + 1
            break
    else:
        insert_at = start + 1
    lines.insert(insert_at, entry)
    return "\n".join(lines) + "\n"


def rename_section_title(text: str, old: str, new: str) -> str:
    """把文件里的 "## 旧名" 改名为 "## 新名"（分区改名时同步，避免制造孤儿）。"""
    if not text or not old or not new or old == new:
        return text
    out = []
    for ln in text.splitlines():
        s = ln.rstrip()
        if s.startswith("## ") and s[3:].strip() == old:
            out.append(f"## {new}")
        else:
            out.append(ln)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def read_project_memory(workdir: str | Path, aid: str) -> str:
    if not workdir:
        return ""
    return read_text(project_memory_path(workdir, aid))


# 只记本会话读过的原文页码和版本。补记、换项目、换助手均须重新核对。
_reviewed = OrderedDict()
_review_lock = threading.Lock()


def _log_stamp(path):
    # 原地编辑后还原 mtime 的同步工具也会改变 ctime。归档门禁和检索共用版本。
    try:
        info = path.stat()
    except OSError:
        return None
    return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _daily_version(path):
    return _log_stamp(path), _log_stamp(distilled_daily_path(path))


def _track_read(path, session, page, version):
    key = session, path
    with _review_lock:
        prev, seen = _reviewed.get(key, (None, set()))
        if prev != version:
            seen = set()
        seen.add(page)
        _reviewed[key] = (version, seen)
        _reviewed.move_to_end(key)
        if len(_reviewed) > 1024:
            _reviewed.popitem(last=False)


def _missing_page(path, session, version):
    with _review_lock:
        prev, seen = _reviewed.get((session, path), (None, set()))
        if prev != version:
            return 1
        return next((i for i in range(1, version[-1] + 1) if i not in seen), 0)


def daily_contents(path: Path) -> tuple[str, bool]:
    """同一天的归档在前、新补记在后，读写与归档共用一把锁。"""
    with _lock_for(path):
        archived = read_text(distilled_daily_path(path))
        pending = read_text(path)
        if archived.strip() and pending.strip():
            return archived.rstrip("\n") + "\n\n" + pending.lstrip("\n"), False
        return (pending, False) if pending.strip() else (archived, bool(archived.strip()))


def read_daily(workdir: str | Path, aid: str, date: str = "") -> str:
    """按日期读完整时间线，归档后补记也能同时看到。"""
    if not workdir:
        return ""
    return daily_contents(daily_path(workdir, aid, date))[0]


def read_daily_paged(
    workdir: str | Path, aid: str, date: str = "", page: int = 1, per_page: int = 20, *, review_session=None
) -> Dict:
    """单日日志条目分页读取（防长日志整块砸上下文）。

    按空行切段（条目流天然边界），返回 {ok, content, page, pages, total, distilled}；
    无日志时 {ok: False, error: "not_found"}。
    """
    if not workdir:
        return {"ok": False, "error": "no_workdir"}
    path = daily_path(workdir, aid, date)
    version = _daily_version(path)
    raw, distilled = daily_contents(path)
    if not raw.strip():
        return {"ok": False, "error": "not_found"}
    entries, total, page, pages = _page_blocks(_daily_blocks(raw), page, per_page)
    if review_session is not None and not distilled and version == _daily_version(path):
        _track_read(path, review_session, page, (*version, per_page, pages))
    return {
        "ok": True,
        "content": "\n\n".join(entries),
        "page": page,
        "pages": pages,
        "total": total,
        "distilled": distilled,
    }


_ENTRY_HEAD_RE = re.compile(r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \| (?P<lvl>DEBUG|INFO|WARNING|ERROR) \| ")


_DAILY_BREAK = re.compile(r"\n\s*\n")


def _daily_blocks(raw):
    """逐条读取，避免为分页和计数同时保留整天的条目副本。"""
    start = 0
    for gap in _DAILY_BREAK.finditer(raw):
        if block := raw[start : gap.start()].strip():
            yield block
        start = gap.end()
    if block := raw[start:].strip():
        yield block


def _page_blocks(blocks, page, per_page):
    """只保留一页。请求页超界时，保留最后一页，仍返回准确总数。"""
    page = max(int(page or 1), 1)
    stop = page * per_page
    items = []
    total = 0
    for block in blocks:
        if total < stop:
            if total % per_page == 0:
                items.clear()
            items.append(block)
        total += 1
    pages = max(1, (total + per_page - 1) // per_page)
    return items, total, min(page, pages), pages


def _parse_entry(block):
    head = _ENTRY_HEAD_RE.match(block)
    if not head:
        return {"ts": "", "level": "", "summary": "", "body": block, "raw": block}
    summary, _, body = block[head.end() :].partition(" | ")
    return {
        "ts": head["ts"],
        "level": head["lvl"],
        "summary": summary.strip(),
        "body": body.strip(),
        "raw": block,
    }


def parse_daily_entries(raw: str) -> List[Dict]:
    """按 loguru 前缀和第一个分隔符拆出摘要，旧的无前缀条目保留完整正文。"""
    return [_parse_entry(block) for block in _daily_blocks(raw)]


def format_daily_entry(ent: Dict, summary_only: bool = False) -> str:
    """条目 → 展示文本：仅摘要时输出「时刻 | 等级 | 摘要」，否则原样。"""
    if not summary_only:
        return str(ent.get("raw") or "")
    if ent.get("ts"):
        return f"{ent['ts']} | {ent['level']} | {ent['summary']}"
    first = str(ent.get("body") or "").splitlines()
    return first[0] if first else ""


def query_daily(
    workdir: str | Path,
    aid: str,
    from_date: str = "",
    to_date: str = "",
    levels: Optional[List[str]] = None,
    search: str = "",
    summary_only: bool = False,
    page: int = 1,
    per_page: int = 20,
) -> Dict:
    """跨天日志结构化查询（运维视图）：日期范围 + 等级 + 搜索 + 仅摘要。

    天间旧→新（时间线正序），含已蒸馏文件；等级过滤时无前缀条目不命中；
    search 先按正则（忽略大小写），编译失败回落子串（结果带 search_mode）。
    条目流统一分页。非法日期抛 ValueError。返回
    {ok, content, page, pages, total, matched, days, search_mode}。
    """
    if not workdir:
        return {"ok": False, "error": "no_workdir"}
    for v in (from_date, to_date):
        if v and not is_date_name(v):
            raise ValueError(f"非法日期: {v!r}（须为 YYYY-MM-DD）")
    d = project_dir(workdir, aid)
    if not d.exists():
        return {"ok": False, "error": "not_found"}
    pat = None
    if search:
        try:
            pat = re.compile(search, re.IGNORECASE)
        except re.error:
            pat = None
    q = search.strip().lower()
    lv = {str(x).upper() for x in (levels or [])}
    total = 0
    days = []

    def matches():
        nonlocal total
        for day in daily_dates(workdir, aid):
            if (from_date and day < from_date) or (to_date and day > to_date):
                continue
            for block in _daily_blocks(read_daily(workdir, aid, day)):
                total += 1
                if lv and (not (head := _ENTRY_HEAD_RE.match(block)) or head["lvl"] not in lv):
                    continue
                if search and not (pat.search(block) if pat is not None else q in block.lower()):
                    continue
                if not days or days[-1] != day:
                    days.append(day)
                yield block

    items, matched, page, pages = _page_blocks(matches(), page, per_page)
    return {
        "ok": True,
        "content": "\n".join(format_daily_entry(_parse_entry(b), True) for b in items)
        if summary_only
        else "\n\n".join(items),
        "page": page,
        "pages": pages,
        "total": total,
        "matched": matched,
        "days": days,
        "search_mode": ("regex" if pat is not None else ("text" if search else "")),
    }


def daily_files(workdir, aid):
    """一次列出原始日志和归档，目录项按需提供版本信息。"""
    if not workdir:
        return
    try:
        with os.scandir(project_dir(workdir, aid).absolute()) as files:
            for file in files:
                name = file.name
                if os.path.normcase(name[-3:]) == ".md" and (part := parse_daily_stem(name[:-3])):
                    yield file, *part
    except OSError:
        return


def daily_dates(workdir: str | Path, aid: str) -> list[str]:
    """实际存在的日期，归档和补记按同一天计算。"""
    return sorted({day for _, day, _ in daily_files(workdir, aid)})


@lru_cache(maxsize=2048)
def _has_text(path, stamp):
    # 状态栏只问有没有内容。首个非空块即可确定，一律不保留日志正文。
    with open(path, encoding="utf-8") as file:
        while chunk := file.read(512):
            if chunk.strip():
                return True
    return False


def daily_overview(workdir, aid):
    active = set()
    now = datetime.now().date()
    oldest = now.isoformat()
    latest = ""
    for file, day, archived in daily_files(workdir, aid):
        if archived:
            latest = max(latest, day)
        else:
            oldest = min(oldest, day)
        try:
            if day not in active and (stamp := _log_stamp(file)) and stamp[1] and _has_text(file.path, stamp):
                active.add(day)
        except OSError, UnicodeError:
            continue
    return len(active), (now - datetime.fromisoformat(oldest).date()).days, latest


def list_daily(workdir: str | Path, aid: str, limit: int = DAILY_LOOKBACK) -> List[Dict]:
    """近期日志列表，每天仅列一次。"""
    out = []
    if limit <= 0:
        return out
    for date in reversed(daily_dates(workdir, aid)):
        raw, distilled = daily_contents(daily_path(workdir, aid, date))
        if raw.strip():
            out.append({"date": date, "chars": len(raw.strip()), "distilled": distilled})
            if len(out) >= limit:
                break
    return out


def stale_daily(workdir: str | Path, aid: str, days: int = STALE_DAILY_DAYS) -> List[str]:
    """超过 days 天且**未蒸馏**的日志日期（蒸馏候选，供注入侧 ACTION 提示）。"""
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    return undistilled_before(workdir, aid, before=cutoff)


def daily_exists(workdir: str | Path, aid: str, date: str = "") -> bool:
    """某天日志是否已有内容（门禁判据：今天是否已写过）。"""
    if not workdir:
        return False
    try:
        p = daily_path(workdir, aid, date)
        return p.exists() and p.stat().st_size > 0
    except (ValueError, OSError):
        return False


def undistilled_before(workdir: str | Path, aid: str, before: str = "") -> List[str]:
    """before（YYYY-MM-DD，缺省今天）之前全部未蒸馏日志日期，旧→新（门禁蒸馏清单）。"""
    cutoff = before or today()
    return sorted(day for _, day, archived in daily_files(workdir, aid) if not archived and day < cutoff)


def mark_distilled(workdir: str | Path, aid: str, date: str, *, review_session=None) -> Dict:
    """把 YYYY-MM-DD.md 归档为 YYYY-MM-DD.distilled.md（保留可查，蒸馏时忽略）。

    归档档已存在但 .md 还有残留条目（蒸馏打标之后又有追加，典型是跨天会话
    的尾部条目落回了旧日期文件）时：把残留条目并入归档尾部再删 .md，幂等
    收敛。此前直接返回 already，而蒸馏门禁只认「未蒸馏文件是否存在」——
    打标说已完成、门禁说没完成，两条状态互相锁死（实测发生过）。
    Returns:
        merged: 并入的残留条目数（首次归档为 0）。
    """
    if not workdir:
        return {"ok": False, "error": "no_workdir"}
    if not is_date_name(date or ""):
        return {"ok": False, "error": "bad_date"}
    p = daily_path(workdir, aid, date)
    with _lock_for(p):
        target = distilled_daily_path(p)
        if review_session is not None and p.exists():
            # 归档时在写锁内复核版本，不把读完之后才补写的内容一起标成已整理。
            pending = p.read_text(encoding="utf-8")
            archived = target.read_text(encoding="utf-8") if target.exists() else ""
            if pending.strip():
                count = sum(1 for raw in (archived, pending) for _ in _daily_blocks(raw))
                missing = _missing_page(p, review_session, (*_daily_version(p), 20, (count + 19) // 20))
                if missing:
                    return {
                        "ok": False,
                        "error": f"尚未读完当前版本，请 memory_read(scope=daily, date={date}, page={missing}) 后核对",
                    }
        if target.exists():
            # 读失败不能当作空文件，否则归档会覆盖已写入的内容。
            try:
                residue = p.read_text(encoding="utf-8")
            except FileNotFoundError:
                residue = ""
            if not residue.strip():
                # 空残留（如抖动重试留下的空壳）：直接删掉收敛
                try:
                    p.unlink()
                except OSError:
                    pass
                return {"ok": True, "date": date, "file": str(target), "merged": 0}
            base = target.read_text(encoding="utf-8").rstrip("\n")
            merged = sum(1 for _ in _daily_blocks(residue))
            # 上次可能已合并但删除残留失败，重试不重复归档。
            tail = "\n\n" + residue.strip("\n")
            if not base.endswith(tail):
                _atomic_write(target, base + tail + "\n")
            try:
                p.unlink()
            except OSError as e:
                return {"ok": False, "error": str(e)}
            return {"ok": True, "date": date, "file": str(target), "merged": merged}
        if not p.exists():
            return {"ok": False, "error": "not_found"}
        try:
            os.replace(p, target)
        except OSError as e:
            return {"ok": False, "error": str(e)}
    return {"ok": True, "date": date, "file": str(target), "merged": 0}


# ── 写 ───────────────────────────────────────────────────


def _atomic_write(path: Path, text: str, *, newline=None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline=newline)
    os.replace(tmp, path)


def write_global_memory(aid_dir: Path, content: str) -> bool:
    """整体替换全局记忆 MEMORY.md。"""
    path = global_memory_path(aid_dir)
    with _lock_for(path):
        _atomic_write(path, (content or "").rstrip() + "\n")
    return True


def write_project_memory(workdir: str | Path, aid: str, content: str) -> bool:
    """整体替换项目 MEMORY.md。"""
    if not workdir:
        return False
    path = project_memory_path(workdir, aid)
    with _lock_for(path):
        _atomic_write(path, (content or "").rstrip() + "\n")
    return True


def memory_fingerprint(path: Path) -> str:
    """记忆文件版本指纹（乐观锁 base）：mtime_ns + 字节数 + inode；文件缺失返回 empty。

    memory_read 返回给模型，整体替换时带回校验：不一致 = 磁盘已被别处改过。
    """
    try:
        st = Path(path).stat()
        return f"m{st.st_mtime_ns}c{st.st_size}i{st.st_ino}"
    except OSError:
        return "empty"


def read_versioned(path: Path) -> tuple[str, str]:
    """项目全文和版本在同一读临界区取得，外部改写时拒绝将旧内容与新版本配对。"""
    with _lock_for(path):
        fp = memory_fingerprint(path)
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            text = ""
        if memory_fingerprint(path) != fp:
            raise OSError("读取期间记忆文件有变化，请重新读取")
        return text.strip(), fp


def append_memory_file(path: Path, text: str, section: str = "", *, limit: int = 0, base: str = "") -> Dict:
    """向 MEMORY.md 追加一块内容（不碰已有行；高频「记一条」的低风险通道）。

    section 非空时插入到对应 "## 分区" 块末尾（块不存在则在文件末尾新建该块），
    空则退化为文件末尾追加。已有内容原样保留。
    追加时沿用既有文件的换行符。
    返回 {ok, chars}（写后总字符）或 {ok: False, error}。
    """
    body = (text or "").strip()
    if not body:
        return {"ok": False, "error": "empty"}
    with _lock_for(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open(encoding="utf-8", newline=None) as stream:
                old = stream.read()
                newline = stream.newlines
        except FileNotFoundError:
            old, newline = "", None
        if base and memory_fingerprint(path) != base:
            return {"ok": False, "error": "项目版本已变化"}
        block = section_block_text(old, section) if section else old
        if "\n" + body + "\n" in "\n" + block.strip() + "\n":
            return {"ok": True, "chars": len(old.strip()), "duplicate": True}
        if section:
            new = insert_into_section(old, section, body)
        else:
            new = (old.rstrip("\r\n") + "\n" + body + "\n") if old.strip() else (body + "\n")
        chars = len(new.strip())
        if limit and chars > limit:
            return {"ok": False, "error": f"写入被拒绝：{chars} 字超过上限 {limit}，请先合并旧条目"}
        _atomic_write(path, new, newline=newline if isinstance(newline, str) else None)
    return {"ok": True, "chars": chars}


def write_memory_guarded(
    path: Path,
    content: str,
    base: str = "",
    consolidate: bool = False,
    snapshot=None,
    *,
    before: str = "",
    limit: int = 0,
    require_base: bool = False,
) -> Dict:
    """带护栏的整体替换：乐观锁 + 收缩确认 + 快照，全部在锁内完成。

    base 非空且与磁盘指纹不一致 → conflict（模型基于陈旧上下文，禁止覆盖）。
    现有内容达 SHRINK_CHECK_MIN_CHARS 且新内容 < 现有*SHRINK_RATIO 且未显式
    consolidate → shrink（防拼接不全的「记一条覆盖全部」）。
    校验全过才调 snapshot 回调（异常吞掉，不阻断写入）再原子落盘。
    返回 {ok: True, chars} 或 {ok: False, error, ...细节}。
    """
    body = (content or "").rstrip()
    with _lock_for(path):
        # 读不可信防护：文件存在但连 stat 都失败（网盘同步/杀毒占用/权限抖动）时
        # fingerprint 会回落 "empty" 哨兵——若放行，base="empty" 的「首写」语义
        # 会直接覆盖一个临时读不到的真实文件。fail-closed：拒写。
        exists = path.exists()
        cur_fp = memory_fingerprint(path)
        if exists and cur_fp == "empty":
            return {"ok": False, "error": "unreadable"}
        if base and base != cur_fp:
            return {"ok": False, "error": "conflict", "cur_base": cur_fp}
        if exists:
            try:
                raw = path.read_text(encoding="utf-8", newline="")
                newline = "\r\n" if "\r\n" in raw else "\n"
                original = raw.replace("\r\n", "\n")
                old_text = original.strip()
            except OSError, ValueError:
                # 内容读不到：shrink 检查会拿空串失效，同样拒写
                return {"ok": False, "error": "unreadable"}
        else:
            old_text, original, newline = "", "", None
        if require_base and old_text and not base:
            return {"ok": False, "error": "请先 memory_read(scope=project) 读取当前 base 再修改"}
        if before:
            start = original.find(before)
            if start < 0 or original.find(before, start + 1) >= 0:
                return {"ok": False, "error": "before 必须精确匹配一处原文，请重新读取项目记忆"}
            body = original.replace(before, content, 1)
        new_chars = len(body.strip())
        if limit and new_chars > limit and new_chars >= len(old_text):
            return {"ok": False, "error": f"项目记忆 {new_chars} 字超过上限 {limit}，请先精简"}
        if (
            not consolidate
            and len(old_text) >= SHRINK_CHECK_MIN_CHARS
            and new_chars < len(old_text) * SHRINK_RATIO
        ):
            return {
                "ok": False,
                "error": "shrink",
                "old_chars": len(old_text),
                "new_chars": new_chars,
            }
        if snapshot is not None:
            try:
                snapshot()
            except Exception:
                pass  # 快照失败不阻断写入（与既有语义一致）
        _atomic_write(path, body if before else body + "\n", newline=newline)
    return {"ok": True, "chars": new_chars}


def append_daily(
    workdir: str | Path, aid: str, text: str, date: str = "", level: str = "INFO", summary: str = ""
) -> Dict:
    """追加一条到当日日志（append-only；条目间空行分隔）。

    程序给每条记录打 loguru 风格前缀：`YYYY-MM-DD HH:MM:SS | LEVEL | 摘要 | 细节`。
    时刻与等级是精确字段，由程序生成；模型提供 summary（一句话，便于浏览）与
    text（细节）；level 非法回落 INFO，summary 缺省时退化为三段式。
    正文超 DAILY_ENTRY_MAX_CHARS 直接拒写（日志是索引不是报告）。
    date 参数留给库调用方（工具层对模型侧恒传空 = 系统当日）：日志归属日期
    必须由时钟决定，不允许写入方指定历史日期，否则条目时间戳与文件归属错位。
    """
    if not workdir:
        return {"ok": False, "error": "no_workdir"}
    body = (text or "").strip()
    if not body:
        return {"ok": False, "error": "empty"}
    if len(body) > DAILY_ENTRY_MAX_CHARS:
        return {
            "ok": False,
            "error": "too_long",
            "chars": len(body),
            "limit": DAILY_ENTRY_MAX_CHARS,
        }
    lvl = str(level or "INFO").strip().upper()
    if lvl not in _LOG_LEVELS:
        lvl = "INFO"
    now = datetime.now()
    day = date or now.strftime("%Y-%m-%d")
    path = daily_path(workdir, aid, day)
    # 空行是旧日志格式的条目分隔符，正文内部仅留普通换行。
    body = re.sub(r"\n\s*\n", "\n", body.replace("\r\n", "\n").replace("\r", "\n"))
    title = " ".join((summary or "").split()).replace(" | ", " ｜ ")[:30]
    payload = f"{lvl} | " + (f"{title} | " if title else "") + body
    head = f"{now:%Y-%m-%d %H:%M:%S} | "
    with _lock_for(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        separator = ""
        if path.exists() and (size := path.stat().st_size):
            # 只去除连续重试，不抹掉两次独立执行之间的状态变化。
            with path.open("rb") as stream:
                stream.seek(max(0, size - 4096))
                tail = stream.read().decode("utf-8", errors="ignore").replace("\r\n", "\n")
            last = tail.rstrip().rsplit("\n\n", 1)[-1]
            if _ENTRY_HEAD_RE.match(last) and last[len(head) :] == payload:
                return {"ok": True, "duplicate": True, "date": day, "file": str(path)}
            # 手工记录有时没有末尾换行，仍须保留空行边界和稳定的条目序号。
            separator = "\n" if tail.endswith("\n") else "\n\n"
        with path.open("a", encoding="utf-8") as f:
            f.write(separator + head + payload + "\n")
        chars = len(read_text(path))
    return {"ok": True, "file": str(path), "date": path.stem, "chars": chars}


def clear_memory(aid_dir: Path, workdir: str | Path = "") -> None:
    """清除该助手的全部记忆：全局 MEMORY.md + 项目记忆目录（含 MEMORY.md 与日志）。"""
    (Path(aid_dir) / "ontology.json").unlink(missing_ok=True)
    (Path(aid_dir) / "feedback.json").unlink(missing_ok=True)
    g = global_memory_path(aid_dir)
    with _lock_for(g):
        try:
            if g.exists():
                g.unlink()
        except OSError:
            pass
    if not workdir:
        return
    d = project_dir(workdir, Path(aid_dir).name)
    if not d.exists():
        return
    (d / "ontology.json").unlink(missing_ok=True)
    (d / "feedback.json").unlink(missing_ok=True)
    for f in d.glob("*.md"):
        lock = _lock_for(f)
        with lock:
            try:
                f.unlink()
            except OSError:
                pass


# ── 注入视图 ─────────────────────────────────────────────


def daily_index_text(workdir: str | Path, aid: str, limit: int = DAILY_LOOKBACK) -> str:
    """近期日志索引文本（注入用）；无日志返回空串。"""
    items = list_daily(workdir, aid, limit)
    if not items:
        return ""
    lines = ["近期工作日志（读某天全文加 date=YYYY-MM-DD，长日志自动分页、翻页加 page=N）："]
    for it in items:
        tag = " · 已蒸馏" if it.get("distilled") else ""
        lines.append(f"- {it['date']}（{it['chars']} 字{tag}）")
    return "\n".join(lines)


# ── 快照 ─────────────────────────────────────────────────


def _workdir_key(workdir: str) -> str:
    """workdir → 稳定短哈希（项目快照组目录名，Windows 大小写不敏感）。"""
    norm = os.path.normcase(os.path.normpath(str(workdir)))
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:10]


def snapshot_dir(aid_dir: Path, kind: str, workdir: str = "") -> Path:
    """快照组目录：global 固定组；project 按工作目录哈希分组。非法参数抛 ValueError。"""
    if kind == "global":
        return Path(aid_dir) / SNAPSHOT_DIR_NAME / "global"
    if kind == "project" and workdir:
        return Path(aid_dir) / SNAPSHOT_DIR_NAME / f"project_{_workdir_key(workdir)}"
    raise ValueError(f"非法快照组: kind={kind!r} workdir={workdir!r}")


def _prune_snapshots(sdir: Path) -> None:
    """按文件名（即时间）排序裁剪，只删合法快照名，origin.json 等不动。"""
    snaps = sorted(p for p in sdir.glob("*.md") if _SNAP_NAME_RE.match(p.name))
    for p in snaps[: max(len(snaps) - SNAPSHOT_KEEP, 0)]:
        try:
            p.unlink()
        except OSError:
            pass


def snapshot_memory(aid_dir: Path, kind: str, source: Path, workdir: str = "", *, text: str | None = None) -> Dict:
    """把 source 文件快照入组；源缺失/空白不快照；异常吞掉返回 ok=False（不得阻断主写）。"""
    try:
        src = Path(source)
        if text is None:
            if not src.exists() or src.stat().st_size <= 0:
                return {"ok": False, "error": "no_source"}
            text = src.read_text(encoding="utf-8")
        if not text.strip():
            return {"ok": False, "error": "empty_source"}
        sdir = snapshot_dir(aid_dir, kind, workdir)
        sdir.mkdir(parents=True, exist_ok=True)
        if kind == "project":
            origin = sdir / "origin.json"
            if not origin.exists():
                origin.write_text(json.dumps({"workdir": str(workdir)}, ensure_ascii=False), encoding="utf-8")
        name = datetime.now().strftime("%Y%m%d-%H%M%S") + ".md"
        while (sdir / name).exists():  # 同秒冲突 +1s，保持名格式即时间序
            dt = datetime.strptime(name[:15], "%Y%m%d-%H%M%S") + timedelta(seconds=1)
            name = dt.strftime("%Y%m%d-%H%M%S") + ".md"
        _atomic_write(sdir / name, text)
        _prune_snapshots(sdir)
        return {"ok": True, "file": name}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def list_snapshots(aid_dir: Path, kind: str, workdir: str = "") -> List[Dict]:
    """快照列表（新→旧）：[{"file", "ts", "chars"}]；非法组或无目录返回 []。"""
    try:
        sdir = snapshot_dir(aid_dir, kind, workdir)
    except ValueError:
        return []
    if not sdir.exists():
        return []
    out: List[Dict] = []
    for p in sorted((q for q in sdir.glob("*.md") if _SNAP_NAME_RE.match(q.name)), reverse=True):
        ts = f"{p.name[0:4]}-{p.name[4:6]}-{p.name[6:8]} {p.name[9:11]}:{p.name[11:13]}:{p.name[13:15]}"
        out.append({"file": p.name, "ts": ts, "chars": len(read_text(p).strip())})
    return out


def read_snapshot(aid_dir: Path, kind: str, name: str, workdir: str = "") -> str:
    """读快照全文；name 仅接受 YYYYMMDD-HHMMSS.md（防穿越），非法抛 ValueError。"""
    if not _SNAP_NAME_RE.match(name or ""):
        raise ValueError(f"非法快照名: {name!r}")
    return read_text(snapshot_dir(aid_dir, kind, workdir) / name)


def restore_snapshot(aid_dir: Path, kind: str, name: str, target: Path, workdir: str = "") -> Dict:
    """恢复快照到 target；恢复前 target 现有内容先入快照（可反悔），原子写回。"""
    content = read_snapshot(aid_dir, kind, name, workdir)
    if not content.strip():
        return {"ok": False, "error": "快照缺失、为空或不可读，当前记忆未修改"}
    tgt = Path(target)
    backup = ""
    if tgt.exists() and tgt.stat().st_size > 0:
        r = snapshot_memory(aid_dir, kind, tgt, workdir)
        backup = str(r.get("file") or "")
    _atomic_write(tgt, content)
    return {"ok": True, "restored_from": name, "backup": backup}


# ── 工作目录状态与漂移 ───────────────────────────────────


def _workdir_state_path(aid_dir: Path) -> Path:
    return Path(aid_dir) / WORKDIR_STATE_FILE


def _read_workdir_state(aid_dir: Path) -> Dict:
    try:
        data = json.loads(_workdir_state_path(aid_dir).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_workdir_state(aid_dir: Path, data: Dict) -> None:
    _atomic_write(_workdir_state_path(aid_dir), json.dumps(data, ensure_ascii=False))


def touch_workdir(aid_dir: Path, workdir: str) -> None:
    """记录最近使用的工作目录（仅变化时落盘；memory 工具每次带 workdir 调用）。"""
    if not workdir:
        return
    data = _read_workdir_state(aid_dir)
    if data.get("last_workdir") != str(workdir):
        data["last_workdir"] = str(workdir)
        _write_workdir_state(aid_dir, data)


def detect_workdir_drift(aid_dir: Path, workdir: str) -> Dict:
    """漂移检测：当前项目记忆为空而上次工作目录有记忆 → 可能换了目录（提示，不自动动）。

    当前记忆非空视为正常（顺带 touch）；无记录/同目录/旧记忆为空/已忽略 → 不报。
    """
    if not workdir:
        return {"drifted": False}
    if read_project_memory(workdir, Path(aid_dir).name).strip():
        touch_workdir(aid_dir, workdir)
        return {"drifted": False}
    data = _read_workdir_state(aid_dir)
    old = str(data.get("last_workdir") or "")
    if not old or os.path.normcase(old) == os.path.normcase(str(workdir)):
        return {"drifted": False}
    if _workdir_key(old) in (data.get("dismissed") or []):
        return {"drifted": False}
    old_mem = read_project_memory(old, Path(aid_dir).name).strip()
    if not old_mem:
        return {"drifted": False}
    return {"drifted": True, "old_workdir": old, "old_chars": len(old_mem)}


def dismiss_drift(aid_dir: Path, workdir: str) -> None:
    """把某工作目录加入忽略名单（用户明确说不是漂移）。"""
    if not workdir:
        return
    data = _read_workdir_state(aid_dir)
    key = _workdir_key(workdir)
    dismissed = list(data.get("dismissed") or [])
    if key not in dismissed:
        dismissed.append(key)
        data["dismissed"] = dismissed
        _write_workdir_state(aid_dir, data)


def migrate_project_memory(aid_dir: Path, old_workdir: str, new_workdir: str) -> Dict:
    """把旧工作目录的项目记忆整体迁到新目录（MEMORY.md + 全部日志）；仅新位置记忆为空时允许。

    旧目录文件保留不删（安全）；迁移后 touch 新目录，漂移自然消失。
    """
    if not old_workdir or not new_workdir:
        return {"ok": False, "error": "bad_args"}
    if os.path.normcase(old_workdir) == os.path.normcase(new_workdir):
        return {"ok": False, "error": "same_dir"}
    aid = Path(aid_dir).name
    if read_project_memory(new_workdir, aid).strip():
        return {"ok": False, "error": "target_not_empty"}
    src_dir = project_dir(old_workdir, aid)
    if not src_dir.exists():
        return {"ok": False, "error": "no_source"}
    dst_dir = project_dir(new_workdir, aid)
    dst_dir.mkdir(parents=True, exist_ok=True)
    moved: List[str] = []
    for f in sorted(src_dir.glob("*.md")):
        parsed = parse_daily_stem(f.stem)
        if f.name != PROJECT_MEMORY_FILE and parsed is None:
            continue  # 用户杂项文件不迁
        _atomic_write(dst_dir / f.name, read_text(f))
        moved.append(f.name)
    if not moved:
        return {"ok": False, "error": "no_source"}
    for filename in ("ontology.json", "feedback.json"):
        ontology = src_dir / filename
        if ontology.is_file() and not (dst_dir / ontology.name).exists():
            _atomic_write(dst_dir / ontology.name, ontology.read_text(encoding="utf-8"))
            moved.append(ontology.name)
    touch_workdir(aid_dir, new_workdir)
    return {"ok": True, "moved": moved}
