# -*- coding: utf-8 -*-
"""
Diff 纯 HTML 生成面（自 plugins/qt_frontend/utils/diff_viewer.py 拆出，零 Qt 依赖）。

职责：
  1. DiffHunkMerger - 相邻 hunk 合并（间距 ≤ 5 行成片）
  2. DiffHtmlGenerator - Git diff → Cursor/VS Code 风格 HTML 报告
  3. ToolPayloadHtmlGenerator - 工具调用参数 → 审阅 HTML
  4. 主题 CSS / 客户端高亮 JS / 语言映射等纯文本模板与常量

拆分动机：启动链（message_card / diff_review_tab 等）只需 HTML 生成，
可独立使用本模块，窗口入口见 diff_viewer.py。本模块禁止 import 任何 Qt 符号。
"""

import ast
import difflib
import re
from pathlib import Path
from typing import Dict, List

import orjson as json
from loguru import logger

# Pygments 语法高亮（行内 diff 高亮子系统，确保 diff 弹窗预渲染文件不依赖 JS 即有着色）
from .diff_highlight import (
    _highlight_code_line,
    _highlighted_word_diff_html,
    _get_diff_lexer,
    set_diff_highlight_style,
)
from .diff_review_html import PAYLOAD_CONTROLS, REVIEW_PANELS, review_style, review_toolbar
from .diff_review_script import REVIEW_CONTROLS

_HUNK_COUNTS = re.compile(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
_HUNK_HEADER_PATTERN = re.compile(r"@@ -(\d+),?\d* \+(\d+),?\d* @@")

# 扩展名 → 高亮语言标签（仅用于决定客户端用哪套着色规则；'other' 不高亮）
_LANG_EXT_MAP = {
    "py": "py",
    "pyi": "py",
    "js": "js",
    "mjs": "js",
    "cjs": "js",
    "jsx": "jsx",
    "ts": "ts",
    "tsx": "tsx",
    "java": "java",
    "go": "go",
    "rs": "rust",
    "c": "c",
    "h": "c",
    "cpp": "cpp",
    "cc": "cpp",
    "cxx": "cpp",
    "hpp": "cpp",
    "cs": "csharp",
    "rb": "ruby",
    "php": "php",
    "sh": "sh",
    "bash": "sh",
    "zsh": "sh",
    "fish": "sh",
    "sql": "sql",
    "json": "json",
    "jsonc": "json",
    "yml": "yaml",
    "yaml": "yaml",
    "toml": "toml",
    "ini": "ini",
    "cfg": "ini",
    "conf": "ini",
    "lua": "lua",
    "kt": "kt",
    "kts": "kt",
    "swift": "swift",
    "r": "r",
    "dart": "dart",
    "vue": "vue",
    "xml": "xml",
    "html": "html",
    "htm": "html",
    "css": "css",
    "scss": "css",
    "less": "css",
    "md": "md",
    "markdown": "md",
}


# ==========================================================================
# 1. Hunk 合并器
# ==========================================================================
class DiffHunkMerger:
    """将间距过小的相邻 hunk 合并为一个大块，减少碎片化展示。

    触发条件:
      - 两个相邻 hunk 之间的 context 行数 ≤ MERGE_THRESHOLD
    """

    MERGE_THRESHOLD = 5

    @classmethod
    def merge_file_hunks(cls, lines: List[str]) -> List[str]:
        """顺序累积正文计数，仅在一组结束时改写合并后的头，保留其余行原文。"""
        result: List[str] = []
        header = None
        merged = False
        old_start = new_start = old_count = new_count = 0

        def finish():
            if merged and header is not None:
                result[header] = f"@@ -{old_start},{old_count} +{new_start},{new_count} @@"

        for line in lines:
            if line.startswith("@@"):
                match = _HUNK_HEADER_PATTERN.search(line)
                starts = (int(match[1]), int(match[2])) if match else None
                if header is not None and starts is not None:
                    old_gap = starts[0] - old_start - old_count
                    new_gap = starts[1] - new_start - new_count
                    if min(old_gap, new_gap) >= 0 and 0 < max(old_gap, new_gap) <= cls.MERGE_THRESHOLD:
                        merged = True
                        continue
                finish()
                merged = False
                header = len(result) if starts is not None else None
                if starts is not None:
                    old_start, new_start = starts
                    old_count = new_count = 0
            elif header is not None and not line.startswith("\\"):
                # hunk 内的 ---、+++ 也是增删正文，缺失末尾换行的提示不占源码行号。
                old_count += not line.startswith("+")
                new_count += not line.startswith("-")
            result.append(line)
        finish()
        return result if len(result) != len(lines) else lines


# ==========================================================================
# 2. CSS 主题 — Cursor/VS Code 风格（深浅两套，按当前主题自动切换）
# ==========================================================================
# CSS 变量模板：_build_theme_css(light) 依据主题模式填充 :root 变量，
# 其余规则统一使用 var() 引用，深浅模式仅需替换变量块，无需维护两套 CSS。
_THEME_CSS_TPL = r"""
<style>
    :root {
__ROOT_VARS__
    }
    * { margin:0; padding:0; box-sizing:border-box; }
    body {
        font-family:var(--sans); background:var(--bg); color:var(--text);
        line-height:1.5; height:100vh; overflow:hidden; font-size:12px;
        user-select:none;
    }
    /* 代码区域可选中，UI 元素保持不可选中 */
    .du-code, .ds-code, .file-tools input { user-select:text; -webkit-user-select:text; }

    /* ---- Layout ---- */
    .app { display:flex; height:100vh; }

    /* ---- 文件选择菜单 ---- */
    .file-tools input {
        width:100%; padding:5px 8px; background:var(--bg);
        border:1px solid var(--border); border-radius:4px;
        color:var(--text); font-size:11px; outline:none;
    }
    .file-tools input:focus { border-color:var(--accent); }
    .tree-list { flex:1; overflow-y:auto; padding:2px 0; }
    .tree-item {
        display:flex; align-items:center; padding:6px 10px 6px 12px;
        cursor:pointer; border-left:3px solid transparent;
        color:var(--text); font-size:11px; text-decoration:none;
        transition:background 0.1s;
    }
    .tree-item:hover { background:var(--hover-bg); }
    .tree-item.active { background:var(--accent-bg); border-left-color:var(--accent); }
    .tree-item .info { flex:1; min-width:0; }
    .tree-item .name {
        font-family:var(--mono); font-size:11px; white-space:nowrap;
        overflow:hidden; text-overflow:ellipsis; display:block;
    }
    .tree-item .dir {
        font-size:9px; color:var(--text3); white-space:nowrap;
        overflow:hidden; text-overflow:ellipsis; display:block;
    }
    .tree-badge {
        font-size:9px; padding:1px 5px; border-radius:8px;
        font-weight:500; flex-shrink:0; margin-left:4px;
    }
    .tree-badge.add { background:var(--green-bg); color:var(--green); }
    .tree-badge.del { background:var(--red-bg); color:var(--red); }
    .tree-badge.new { background:var(--green-bg2); color:var(--green); }
    .tree-badge.rm  { background:var(--red-bg2); color:var(--red); }

    /* ---- Content ---- */
    .content { flex:1; display:flex; flex-direction:column; overflow:hidden; }

    .diff-scroll { flex:1; min-width:0; overflow:auto; }

    .du-row, .ds-pair {
        display:flex; align-items:stretch; min-height:var(--lh);
        font:var(--fs)/var(--lh) var(--mono);
    }
    .ds-side { flex:1; min-width:0; display:flex; align-items:stretch; }
    .du-num, .ds-num { text-align:right; user-select:none; }
    .du-code, .ds-code { flex:1; line-height:var(--lh); }
    .ds-pair.del .ds-side:first-child .ds-num { color:var(--red); }
    .ds-pair.add .ds-side:last-child .ds-num { color:var(--green); }
    .ds-pair.mod .ds-side:first-child .ds-num { color:var(--red); }
    .ds-pair.mod .ds-side:last-child .ds-num { color:var(--green); }

    /* 客户端着色按主题复用规则，长行中每个词元无需单独解析内联样式。 */
    .hl-comment {color:#6e7781;}
    .hl-string {color:#0a3069;}
    .hl-number {color:#0550ae;}
    .hl-key {color:#cf222e;}
    .hl-call {color:#8250df;}
    :root[data-theme=dark] .hl-comment {color:#6272A4;}
    :root[data-theme=dark] .hl-string {color:#F1FA8C;}
    :root[data-theme=dark] .hl-number {color:#BD93F9;}
    :root[data-theme=dark] .hl-key {color:#FF79C6;}
    :root[data-theme=dark] .hl-call {color:#50FA7B;}

    /* ---- Fold button ---- */
    .fold-btn {
        display:flex; align-items:center; justify-content:center;
        padding:4px 14px;
        background:var(--accent-bg);
        border-top:1px solid var(--accent-border);
        border-bottom:1px solid var(--accent-border);
        color:var(--accent); cursor:pointer;
        font-size:10px; font-family:var(--sans); gap:6px;
        user-select:none; transition:all 0.15s ease;
    }
    .fold-btn:hover {
        background:var(--accent-bg-hover);
        color:var(--accent-fg-hover);
    }
    .fold-btn:active {
        background:var(--accent-bg-active);
    }

    /* ---- 自绘 tooltip（替代浏览器原生 title 提示，样式对齐全局 tooltip 规范） ---- */
    .drifox-tip {
        display:none;
        position:fixed; z-index:9999;
        max-width:min(340px, 70vw);
        background:var(--bg3); color:var(--text);
        border:1px solid var(--border); border-radius:6px;
        padding:4px 8px;
        font-size:11px; line-height:1.45;
        font-family:var(--sans);
        box-shadow:0 4px 14px rgba(0,0,0,0.18);
        pointer-events:none;
        white-space:pre-wrap; overflow-wrap:anywhere;
    }

    /* ---- Empty state ---- */
    .empty-state {
        text-align:center; padding:80px 20px; color:var(--text2);
    }
    .empty-state .icon { font-size:48px; opacity:0.3; margin-bottom:12px; }
    .empty-state h2 { font-size:16px; font-weight:600; color:var(--text); }

    /* ---- Scrollbar ---- */
    ::-webkit-scrollbar { width:6px; height:6px; }
    ::-webkit-scrollbar-track { background:transparent; }
    ::-webkit-scrollbar-thumb { background:var(--scroll-thumb); border-radius:3px; }
    ::-webkit-scrollbar-thumb:hover { background:var(--scroll-thumb-hover); }
    /* 代码区域滚动条极细，减少视觉杂乱 */
    .du-code::-webkit-scrollbar, .ds-code::-webkit-scrollbar { height:3px; }
    .du-code::-webkit-scrollbar-thumb, .ds-code::-webkit-scrollbar-thumb { background:var(--scroll-thumb-code); }
    .du-code::-webkit-scrollbar-thumb:hover, .ds-code::-webkit-scrollbar-thumb:hover { background:var(--scroll-thumb-code-hover); }

</style>
"""

# 深浅两套 :root 变量块（与 _THEME_CSS_TPL 中的 __ROOT_VARS__ 占位符对应）
_THEME_VARS_DARK = """        --bg: #0d1117;
        --bg2: #161b22;
        --bg3: #1c2128;
        --border: #30363d;
        --text: #c9d1d9;
        --text2: #8b949e;
        --text3: #6e7681;
        --accent: #58a6ff;
        --accent-bg: rgba(56,139,253,0.15);
        --accent-bg-2: rgba(88,166,255,0.1);
        --accent-bg-hover: rgba(56,139,253,0.22);
        --accent-bg-active: rgba(56,139,253,0.30);
        --accent-fg-hover: #79c0ff;
        --accent-border: rgba(56,139,253,0.18);
        --green: #3fb950;
        --green-bg: rgba(63,185,80,0.12);
        --green-bg2: rgba(63,185,80,0.18);
        --green-border: rgba(63,185,80,0.3);
        --red: #f85149;
        --red-bg: rgba(248,81,73,0.12);
        --red-bg2: rgba(248,81,73,0.18);
        --red-border: rgba(248,81,73,0.3);
        --purple: #a371f7;
        --purple-bg: rgba(163,113,247,0.15);
        --code-fg: #d0d0d0;
        --hover-bg: rgba(255,255,255,0.03);
        --hover-bg2: rgba(255,255,255,0.04);
        --empty-bg: rgba(255,255,255,0.01);
        --word-add-bg: rgba(63,185,80,0.3);
        --word-add-fg: #d0ffd0;
        --word-del-bg: rgba(248,81,73,0.3);
        --word-del-fg: #ffd0d0;
        --scroll-thumb: rgba(255,255,255,0.12);
        --scroll-thumb-hover: rgba(255,255,255,0.22);
        --scroll-thumb-code: rgba(255,255,255,0.10);
        --scroll-thumb-code-hover: rgba(255,255,255,0.20);
        --radius: 6px;
        --mono: 'Cascadia Code','JetBrains Mono','Fira Code','Consolas','Monaco',monospace;
        --sans: -apple-system,BlinkMacSystemFont,'Segoe UI','Noto Sans SC',sans-serif;
        --lh: 22px;
        --fs: 12.5px;"""

_THEME_VARS_LIGHT = """        --bg: #ffffff;
        --bg2: #f6f8fa;
        --bg3: #eaeef2;
        --border: #d0d7de;
        --text: #24292f;
        --text2: #57606a;
        --text3: #8c959f;
        --accent: #0969da;
        --accent-bg: rgba(9,105,218,0.10);
        --accent-bg-2: rgba(9,105,218,0.08);
        --accent-bg-hover: rgba(9,105,218,0.18);
        --accent-bg-active: rgba(9,105,218,0.28);
        --accent-fg-hover: #0550ae;
        --accent-border: rgba(9,105,218,0.25);
        --green: #1a7f37;
        --green-bg: rgba(26,127,55,0.12);
        --green-bg2: rgba(26,127,55,0.20);
        --green-border: rgba(26,127,55,0.30);
        --red: #cf222e;
        --red-bg: rgba(207,34,46,0.10);
        --red-bg2: rgba(207,34,46,0.18);
        --red-border: rgba(207,34,46,0.30);
        --purple: #8250df;
        --purple-bg: rgba(130,80,223,0.12);
        --code-fg: #1f2328;
        --hover-bg: rgba(0,0,0,0.04);
        --hover-bg2: rgba(0,0,0,0.06);
        --empty-bg: rgba(0,0,0,0.02);
        --word-add-bg: rgba(26,127,55,0.22);
        --word-add-fg: #0d5c2d;
        --word-del-bg: rgba(207,34,46,0.20);
        --word-del-fg: #9d1c24;
        --scroll-thumb: rgba(0,0,0,0.15);
        --scroll-thumb-hover: rgba(0,0,0,0.25);
        --scroll-thumb-code: rgba(0,0,0,0.12);
        --scroll-thumb-code-hover: rgba(0,0,0,0.20);
        --radius: 6px;
        --mono: 'Cascadia Code','JetBrains Mono','Fira Code','Consolas','Monaco',monospace;
        --sans: -apple-system,BlinkMacSystemFont,'Segoe UI','Noto Sans SC',sans-serif;
        --lh: 22px;
        --fs: 12.5px;"""


def _build_theme_css(light: bool) -> str:
    """按深浅模式生成完整 CSS（替换 :root 变量块，规则统一走 var()）"""
    vars_block = _THEME_VARS_LIGHT if light else _THEME_VARS_DARK
    return _THEME_CSS_TPL.replace("__ROOT_VARS__", vars_block)


def _detect_light_theme() -> bool:
    """检测当前应用主题是否为浅色模式（失败时回退深色）"""
    try:
        from .theme_manager import theme_manager

        return bool(theme_manager.is_light_theme())
    except Exception:
        return False


# ==========================================================================
# 客户端语法高亮脚本（注入到 DiffHtmlGenerator 生成的 <script> 内，
# 叠加在 word-diff 之上，统一处理 Python 预渲染与 JS 懒加载两条路径）
# ==========================================================================
DIFF_HIGHLIGHT_JS = r"""
// ============ 语法高亮（客户端，叠加在 word-diff 之上）============
var HL_KW = new Set(['if','else','elif','for','while','return','def','class','import','from','as','with','try','except','final','in','not','and','or','is','None','True','False','null','true','false','function','var','let','const','new','await','async','yield','public','private','protected','static','void','int','float','double','string','bool','boolean','struct','enum','interface','type','package','fn','match','case','when','then','end','do','of','to','this','self','super','print','echo','raise','throw','catch','using','namespace','export','default','switch','break','continue','pass','lambda','global','nonlocal','assert','del','goto','unsigned','long','char','typeof','instanceof','extends','implements','trait','where','mut','pub','mod','macro','select','group','order','by','insert','update','delete','create','table','values','set','into','nullptr','auto','constexpr','virtual','override','template','typename','func','protocol','init','guard']);

function hlTok(src, lang){
  if(!src) return '';
  src=String(src);
  if(lang==='other'||lang==='') return esc(src);
  var out='', i=0, plain=0, n=src.length;
  var lineC = (lang==='py'||lang==='ruby'||lang==='rb'||lang==='sh'||lang==='bash'||lang==='yaml'||lang==='yml'||lang==='toml'||lang==='r'||lang==='sql'||lang==='lua') ? '#' : '//';
  function span(kind,end){
    if(plain<i) out+=esc(src.slice(plain,i));
    out+='<span class="hl-'+kind+'">'+esc(src.slice(i,end))+'</span>';
    plain=i=end;
  }
  while(i<n){
    if(src[i]==='/'&&src[i+1]==='*'){ var j=src.indexOf('*/',i+2); j=(j<0)?n:(j+2); span('comment',j); continue; }
    if(lineC==='//'&&src[i]==='/'&&src[i+1]==='/'){ var e=src.indexOf('\n',i); e=(e<0)?n:e; span('comment',e); continue; }
    if(lineC==='#'&&src[i]==='#'){ var e=src.indexOf('\n',i); e=(e<0)?n:e; span('comment',e); continue; }
    var c=src[i];
    if(c==='"'||c==="'"||c==='`'){
      var q=c, j=i+1;
      if((q==='"'||q==="'")&&src[i+1]===q&&src[i+2]===q){ q=src.substr(i,3); j=i+3; }
      while(j<n){ if(src[j]==='\\'){ j+=2; continue; } if(src.substr(j,q.length)===q){ j+=q.length; break; } j++; }
      span('string',j); continue;
    }
    if((c>='0'&&c<='9')||(c==='.'&&src[i+1]>='0'&&src[i+1]<='9')){
      var j=i; while(j<n&&/[0-9a-fA-FxXoObBeE._]/.test(src[j])) j++;
      span('number',j); continue;
    }
    if(/[A-Za-z_$]/.test(c)){
      var j=i; while(j<n&&/[A-Za-z0-9_$]/.test(src[j])) j++;
      var w=src.slice(i,j); var k=j; while(k<n&&src[k]===' ') k++;
      if(HL_KW.has(w)) span('key',j);
      else if(src[k]==='(') span('call',j);
      else i=j;
      continue;
    }
    i++;
  }
  return out+esc(src.slice(plain));
}

"""


# ==========================================================================
# 3. HTML 生成器
# ==========================================================================
class DiffHtmlGenerator:
    """Git Diff HTML 生成器 - Cursor 风格"""

    @classmethod
    def escape_html(cls, text: str) -> str:
        if not text:
            return ""
        return (
            text.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
            .replace("'", "&#39;")
        )

    @classmethod
    def _lang_for_path(cls, path: str) -> str:
        ext = Path(path).suffix.lstrip(".").lower()
        return _LANG_EXT_MAP.get(ext, "other")

    @classmethod
    def generate_html_report(
        cls,
        diff_output: str,
        session_id: str = "",
        lazy_load: bool = True,
        default_view: str = "unified",
        light: bool | None = None,
    ) -> str:
        if diff_output is None:
            diff_output = ""
        if default_view not in ("unified", "split"):
            default_view = "unified"

        # 深浅模式：未显式指定时跟随应用当前主题
        if light is None:
            light = _detect_light_theme()
        # 同步 Pygments 服务端高亮风格（与 message_card 一致：浅色用 friendly，深色用 dracula）
        set_diff_highlight_style("friendly" if light else "dracula")
        theme = "light" if light else "dark"
        theme_css = _build_theme_css(light)

        files = cls._parse_diff(diff_output)
        total_files = len(files)

        tree_items = []
        blocks = []
        # 审阅页每次只显示一个文件，其余文件在选择时生成。
        # 初始视口约两屏内保留预渲染；更长的补丁只传行数据，避免提前解析两份布局。
        preload_lines = 48 if lazy_load else 120
        files_meta = cls._gen_files_meta(files)

        toolbar = ""
        if files:
            # 与导航索引一致，连续的增删行算作一处改动。
            changes = 0
            in_change = False
            for line in files[0]["lines"]:
                changed = bool(line) and line[0] in "+-"
                if changed and not in_change:
                    changes += 1
                in_change = changed
            toolbar = review_toolbar(files[0], default_view, changes)

        for i, fi in enumerate(files):
            fid = f"file-{i}"
            tree_items.append(cls._tree_item(fi, fid))
            # 压缩后的源码可能单行就有数万词元，同样交给客户端按当前布局着色。
            if (
                (not lazy_load or i == 0)
                and len(fi["lines"]) <= preload_lines
                and sum(map(len, fi["lines"])) <= 48 * 1024
            ):
                blocks.append(cls._file_block(fi, fid, default_view))
            else:
                hidden = " hidden" if i else ""
                blocks.append(
                    f'<div class="file-block" id="{fid}" data-lang="{cls._lang_for_path(fi["path"])}" '
                    f'data-placeholder="true"{hidden}></div>'
                )
                lines_json = json.dumps(fi["lines"]).decode("utf-8").replace("<", "\\u003C")
                blocks.append(f'<script type="application/json" id="ld-{fid}">{lines_json}</script>')
                del lines_json
            # 解析记录只在本方法内使用，拼接大文档前释放已序列化的行。
            del fi["lines"]

        tree_html = "".join(tree_items)
        blocks_html = "".join(blocks)
        del blocks
        if not files:
            blocks_html = """<div class="empty-state"><div class="icon" aria-hidden="true"></div>
                <h2>没有可显示的文件差异</h2></div>"""
        dv = json.dumps(default_view).decode("utf-8")

        return f"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="{theme}">
<head><meta charset="UTF-8"><title>文件差异对比</title>{theme_css}{review_style(light)}</head>
<body>
<div class="app">
<div class="file-menu">
    <div class="sb-hdr">已修改的文件 ({total_files})
        <span class="totals">+{sum(f["additions"] for f in files)}　−{sum(f["deletions"] for f in files)}</span>
    </div>
    <div class="file-tools"><input type="search" aria-label="搜索文件" placeholder="搜索文件…">
        <button class="choice sort-choice" title="文件排序">原顺序</button>
    </div>
    <div class="progress"><label><input type="checkbox"> 仅未审阅</label><span></span></div>
    <div class="tree-list">{tree_html}</div>
    <div class="no-results" hidden>没有匹配的文件</div>
</div>
<div class="content">
    {toolbar}
    {REVIEW_PANELS if files else ""}
    <div class="review-body"><div class="diff-scroll" id="diff-scroll">{blocks_html}</div>
        <div class="rail" aria-label="改动分布"><div class="rail-marks"></div><i></i></div>
    </div>
</div>
</div>
<script>
window._dm={files_meta};
window._cv={dv};

function esc(s){{
    return s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}}

function wd(o,n,highlight){{
    if(o.length+n.length>2000)return{{o:highlight(o),n:highlight(n)}};
    var a=Array.from(o),b=Array.from(n),ma=a.length,mb=b.length,p=0,ss=0;
    while(p<ma&&p<mb&&a[p]===b[p])p++;
    while(ss<ma-p&&ss<mb-p&&a[ma-1-ss]===b[mb-1-ss])ss++;
    var pre=highlight(a.slice(0,p).join('')),suf=highlight(a.slice(ma-ss).join(''));
    var om=a.slice(p,ma-ss).join(''),nm=b.slice(p,mb-ss).join('');
    return{{o:pre+(om?'<span class="w-del">'+highlight(om)+'</span>':'')+suf,
             n:pre+(nm?'<span class="w-add">'+highlight(nm)+'</span>':'')+suf}};
}}

// ---- Unified: block-based rows ----
function uRow(on,nn,cd,dt){{
    return '<div class="du-row" data-type="'+dt+'">'+
        '<span class="du-num">'+(on||'')+'</span>'+
        '<span class="du-num">'+(nn||'')+'</span>'+
        '<span class="du-code">'+(cd||'')+'</span></div>';
}}

// ---- Split: pair-based rows ----
function sPair(cls,on,nn,oc,nc,dt){{
    return '<div class="ds-pair '+cls+'" data-type="'+(dt||'')+'">'+
        '<div class="ds-side"><span class="ds-num">'+(on||'')+'</span><span class="ds-code">'+(oc||'')+'</span></div>'+
        '<div class="ds-side"><span class="ds-num">'+(nn||'')+'</span><span class="ds-code">'+(nc||'')+'</span></div></div>';
}}

// ---- 自绘 tooltip（样式对齐全局自定义 tooltip：主题色实底、圆角6px、细边框） ----
var _tipEl=null;
function _getTip(){{
    if(!_tipEl){{
        _tipEl=document.createElement('div');
        _tipEl.className='drifox-tip';
        document.body.appendChild(_tipEl);
    }}
    return _tipEl;
}}
function _showTipFor(el){{
    var t=el.getAttribute('data-tip');
    if(!t){{_hideTip();return;}}
    var tip=_getTip();
    tip.textContent=t;
    tip.style.display='block';
    var r=el.getBoundingClientRect();
    var tw=tip.offsetWidth,th=tip.offsetHeight;
    var x=Math.min(Math.max(r.left+r.width/2-tw/2,4),window.innerWidth-tw-4);
    var y=r.top-th-6;
    if(y<4)y=r.bottom+6;             // 上方放不下 → 放下方
    if(y+th>window.innerHeight-4)y=window.innerHeight-th-4;
    tip.style.left=x+'px';tip.style.top=y+'px';
}}
function _hideTip(){{
    if(_tipEl)_tipEl.style.display='none';
}}
document.addEventListener('mouseover',function(e){{
    var t=e.target;
    var el=t&&t.closest?t.closest('[data-tip]'):null;
    if(el&&el!==_lastTipEl){{_lastTipEl=el;_showTipFor(el);}}
    else if(!el){{_lastTipEl=null;_hideTip();}}
}});
document.addEventListener('mouseout',function(e){{
    var t=e.target;
    var el=t&&t.closest?t.closest('[data-tip]'):null;
    if(!el||(e.relatedTarget&&e.relatedTarget.closest&&e.relatedTarget.closest('[data-tip]')!==el)){{
        _lastTipEl=null;_hideTip();
    }}
}});
var _lastTipEl=null;

{DIFF_HIGHLIGHT_JS}
</script>
{REVIEW_CONTROLS}
</body></html>"""

    # ======================================================================
    # Diff 解析
    # ======================================================================
    @classmethod
    def _parse_diff(cls, diff_output: str) -> List[Dict]:
        files = []
        lines = diff_output.rstrip("\n").split("\n")
        current = None
        old_left = new_left = 0
        git_path = None
        has_cr = "\r" in diff_output
        rows = enumerate(lines, 1)
        for i, line in rows:
            if has_cr:
                line = line.removesuffix("\r")
            # 普通正文只检查一次行首。删除行也可能是下一份补丁的文件头，仍按 hunk 剩余行数判断。
            first = line[0] if line else ""
            if first == "d" and line.startswith("diff --git "):
                # 无文本 hunk 的文件（二进制、权限变更）也有独立文件头。
                match = re.match(r'diff --git (?:"(?:\\.|[^"])*"|.*?) ("b/.*"|b/.*)$', line)
                git_path = cls._patch_path(match[1]) if match else None
                current = None
                old_left = new_left = 0
                continue
            if (
                first == "-"
                and old_left <= 0
                and new_left <= 0
                and line.startswith("--- ")
                and i < len(lines)
                and lines[i].startswith("+++ ")
            ):
                old_path = cls._patch_path(line[4:])
                i, new_header = next(rows)
                new_path = cls._patch_path(new_header[4:])
                path = old_path if new_path == "/dev/null" else new_path
                if old_path == "/dev/null":
                    status = "added"
                elif new_path == "/dev/null":
                    status = "deleted"
                else:
                    status = "modified"
                if current is not None and git_path:
                    files.pop()  # mode 行已经创建了这个 Git 文件块。
                current = {"path": path, "status": status, "additions": 0, "deletions": 0, "lines": []}
                files.append(current)
                git_path = None
                # 单文件长补丁没有后续文件头时，不必按 hunk 维护剩余行数。
                # 偏移指向 +++ 行末尾的换行，保留首个正文行的增删标记。
                if len(files) == 1 and len(lines) - i >= 256:
                    start = sum(map(len, lines[:i])) + i - 1
                    if diff_output.find("\n--- ", start) < 0 and diff_output.find("\ndiff --git ", start) < 0:
                        current["additions"] = diff_output.count("\n+", start)
                        current["deletions"] = diff_output.count("\n-", start)
                        del lines[:i]
                        if has_cr:
                            lines = [text.removesuffix("\r") for text in lines]
                        current["lines"] = lines
                        return files
                continue
            if current is None and git_path:
                if line.startswith("new file mode "):
                    status = "added"
                elif line.startswith("deleted file mode "):
                    status = "deleted"
                elif line.startswith(("Binary files ", "old mode ", "rename from ", "copy from ")):
                    status = "modified"
                else:
                    continue
                current = {"path": git_path, "status": status, "additions": 0, "deletions": 0, "lines": []}
                files.append(current)
            if current is None:
                continue
            if first == "@" and (header := _HUNK_COUNTS.match(line)):
                old_left = int(header[1] or 1)
                new_left = int(header[2] or 1)
            elif first == "-":
                current["deletions"] += 1
                old_left -= 1
            elif first == "+":
                current["additions"] += 1
                new_left -= 1
            elif first == " ":
                old_left -= 1
                new_left -= 1
            current["lines"].append(line)
        return files

    @staticmethod
    def _patch_path(field: str) -> str:
        path = field.removesuffix("\r").split("\t", 1)[0]
        if path.startswith('"') and path.endswith('"'):
            try:
                path = ast.literal_eval("b" + path).decode("utf-8", "replace")
            except SyntaxError, ValueError:
                pass
        return path[2:] if path.startswith(("a/", "b/")) else path

    # ---- Tree item ----
    @classmethod
    def _tree_item(cls, fi: Dict, fid: str) -> str:
        p = fi["path"]
        adds = fi["additions"]
        dels = fi["deletions"]
        st = fi.get("status", "modified")
        name = Path(p).name
        d = str(Path(p).parent).replace("\\", "/")
        if d == ".":
            d = ""
        badges = ""
        if st == "added":
            badges += '<span class="tree-badge new">新增</span>'
        elif st == "deleted":
            badges += '<span class="tree-badge rm">删除</span>'
        else:
            if adds > 0:
                badges += f'<span class="tree-badge add">+{adds}</span>'
            if dels > 0:
                badges += f'<span class="tree-badge del">-{dels}</span>'
        dir_h = f'<span class="dir">{cls.escape_html(d)}</span>' if d else ""
        return f'''<a href="#{fid}" class="tree-item" data-target="{fid}" data-tip="{cls.escape_html(p)}">
            <div class="info"><span class="name">{cls.escape_html(name)}</span>{dir_h}</div>{badges}</a>'''

    # ---- File block (pre-rendered) ----
    @classmethod
    def _file_block(cls, fi: Dict, fid: str, default_view: str = "unified") -> str:
        lang = cls._lang_for_path(fi["path"])
        hidden = "" if fid == "file-0" else " hidden"
        rows = cls._gen_rows(fi)
        # 预渲染文件直接显示默认布局，无需等待脚本切换。
        unified_disp = "" if default_view == "unified" else "none"
        split_disp = "" if default_view == "split" else "none"
        return f'''<div class="file-block" id="{fid}" data-lang="{lang}"{hidden}>
            <div class="diff-unified" data-view="unified" style="display:{unified_disp}">{rows["u"]}</div>
            <div class="diff-split" data-view="split" style="display:{split_disp}">{rows["s"]}</div></div>'''

    # ---- Per-line Pygments highlighting helpers ----
    @classmethod
    def _pyg_highlight_line(cls, text: str, lexer) -> str:
        """对单行代码做 Pygments 语法高亮；lexer 为 TextLexer 时等效于 escape_html"""
        try:
            return _highlight_code_line(text, lexer)
        except Exception:
            return cls.escape_html(text)

    @classmethod
    def _pyg_word_diff(cls, old_text: str, new_text: str, lexer) -> tuple:
        """词级差异高亮 + Pygments 语法着色，返回 (old_html, new_html)"""
        try:
            return _highlighted_word_diff_html(old_text, new_text, lexer)
        except Exception:
            return cls._word_diff(old_text, new_text)

    @classmethod
    def _gen_rows(cls, fi: Dict) -> Dict[str, str]:
        """生成统一视图和分列视图的行 HTML。核心逻辑：块状聚合。"""
        lines = fi["lines"]
        lexer = _get_diff_lexer(fi["path"])
        highlight, compare = cls._pyg_highlight_line, cls._pyg_word_diff
        paired: dict[int, str] = {}
        u = []
        s = []
        oln = nln = 1
        i = 0

        while i < len(lines):
            ln = lines[i]

            if ln.startswith("@@"):
                if m := _HUNK_HEADER_PATTERN.search(ln):
                    oln, nln = int(m[1]), int(m[2])
                u.append('<div class="du-row hh" data-type="hunk-header"></div>')
                s.append('<div class="ds-pair hh" data-type="hunk-header"></div>')
                i += 1

            elif ln.startswith("-"):
                # 删除段对应的新增行先在并排视图中着色，读到新增段时复用到单栏。
                start = i
                while i < len(lines) and lines[i].startswith("-"):
                    i += 1
                for index in range(start, i):
                    text = lines[index][1:]
                    following = i + len(paired)
                    if following < len(lines) and lines[following].startswith("+"):
                        old, new = compare(text, lines[following][1:], lexer)
                        kind, change, number = "mod", "modified", nln + len(paired)
                        paired[following] = new
                    else:
                        old = highlight(text, lexer)
                        kind, change, number, new = "del", "deleted", "", ""
                    u.append(
                        f'<div class="du-row" data-type="deleted">'
                        f'<span class="du-num">{oln}</span><span class="du-num"></span>'
                        f'<span class="du-code">{old}</span></div>'
                    )
                    s.append(
                        f'<div class="ds-pair {kind}" data-type="{change}">'
                        f'<div class="ds-side"><span class="ds-num">{oln}</span><span class="ds-code">{old}</span></div>'
                        f'<div class="ds-side"><span class="ds-num">{number}</span><span class="ds-code">{new}</span></div></div>'
                    )
                    oln += 1

            elif ln.startswith("+"):
                new = paired.pop(i, None)
                if new is None:
                    new = highlight(ln[1:], lexer)
                    s.append(
                        '<div class="ds-pair add" data-type="added">'
                        '<div class="ds-side"><span class="ds-num"></span><span class="ds-code"></span></div>'
                        f'<div class="ds-side"><span class="ds-num">{nln}</span><span class="ds-code">{new}</span></div></div>'
                    )
                u.append(
                    f'<div class="du-row" data-type="added">'
                    f'<span class="du-num"></span><span class="du-num">{nln}</span>'
                    f'<span class="du-code">{new}</span></div>'
                )
                nln += 1
                i += 1

            elif ln.startswith(" "):
                ct = highlight(ln[1:], lexer)
                u.append(
                    f'<div class="du-row" data-type="context">'
                    f'<span class="du-num">{oln}</span><span class="du-num">{nln}</span>'
                    f'<span class="du-code">{ct}</span></div>'
                )
                s.append(
                    f'<div class="ds-pair ctx" data-type="context">'
                    f'<div class="ds-side"><span class="ds-num">{oln}</span><span class="ds-code">{ct}</span></div>'
                    f'<div class="ds-side"><span class="ds-num">{nln}</span><span class="ds-code">{ct}</span></div></div>'
                )
                oln += 1
                nln += 1
                i += 1

            else:
                esc = highlight(ln, lexer)
                u.append(
                    f'<div class="du-row" data-type="context">'
                    f'<span class="du-num"></span><span class="du-num"></span>'
                    f'<span class="du-code">{esc}</span></div>'
                )
                s.append(
                    '<div class="ds-pair ctx" data-type="context">'
                    f'<div class="ds-side"><span class="ds-num"></span><span class="ds-code">{esc}</span></div>'
                    '<div class="ds-side"><span class="ds-num"></span><span class="ds-code"></span></div></div>'
                )
                i += 1

        return {"u": "\n".join(u), "s": "\n".join(s)}

    # ---- Word diff ----
    @classmethod
    def _word_diff(cls, old_text: str, new_text: str) -> tuple:
        if len(old_text) + len(new_text) > 2000:
            return cls.escape_html(old_text), cls.escape_html(new_text)
        m = difflib.SequenceMatcher(None, old_text, new_text, autojunk=False)
        o_p, n_p = [], []
        for tag, i1, i2, j1, j2 in m.get_opcodes():
            if tag == "equal":
                o_p.append(cls.escape_html(old_text[i1:i2]))
                n_p.append(cls.escape_html(new_text[j1:j2]))
            elif tag == "delete":
                o_p.append(f'<span class="w-del">{cls.escape_html(old_text[i1:i2])}</span>')
            elif tag == "insert":
                n_p.append(f'<span class="w-add">{cls.escape_html(new_text[j1:j2])}</span>')
            elif tag == "replace":
                o_p.append(f'<span class="w-del">{cls.escape_html(old_text[i1:i2])}</span>')
                n_p.append(f'<span class="w-add">{cls.escape_html(new_text[j1:j2])}</span>')
        return "".join(o_p), "".join(n_p)

    # ---- Files metadata (no lines, for lightweight initial load) ----
    @classmethod
    def _gen_files_meta(cls, files: List[Dict]) -> str:
        data = []
        for i, fi in enumerate(files):
            data.append(
                {
                    "id": f"file-{i}",
                    "path": fi["path"],
                    "additions": fi["additions"],
                    "deletions": fi["deletions"],
                    "status": fi.get("status", "modified"),
                }
            )
        r = json.dumps(data).decode("utf-8")
        return r.replace("<", "\\u003C")

    # ---- Diff generation ----
    @classmethod
    def get_diff_for_files(cls, file_paths: List[str], session_id: str = "") -> str:
        try:
            existing = [f for f in file_paths if Path(f).exists()]
            if not existing:
                logger.warning("[DiffHtml] 没有有效文件路径")
                return ""
            from ..dependencies import base_paths

            bd = base_paths.get_app_data_dir() / "backups" / session_id
            if not bd.exists():
                logger.warning(f"[DiffHtml] 备份目录不存在: {bd}")
                return ""
            parts = []
            for fp in existing:
                try:
                    stem = Path(fp).stem
                    baks = sorted(f for f in bd.glob(f"{stem}*.bak") if not f.name.endswith(".after.bak"))
                    if not baks:
                        continue
                    with open(baks[0], "r", encoding="utf-8", errors="replace") as f:
                        old = f.read()
                    with open(fp, "r", encoding="utf-8", errors="replace") as f:
                        new = f.read()

                    def _nl(c):
                        ls = c.splitlines(keepends=True)
                        if ls and not ls[-1].endswith("\n"):
                            ls[-1] += "\n"
                        return ls

                    d = difflib.unified_diff(
                        _nl(old),
                        _nl(new),
                        fromfile=str(Path(fp).resolve()),
                        tofile=str(Path(fp).resolve()),
                        lineterm="\n",
                        n=10,
                    )
                    dt = "".join(d)
                    if dt:
                        parts.append(dt)
                except Exception as e:
                    logger.warning(f"[DiffHtml] 对比失败 {fp}: {e}")
            return "\n".join(parts)
        except Exception as e:
            logger.error(f"[DiffHtml] 获取 diff 失败: {e}")
            return ""


# ==========================================================================
# 4. 工具调用参数审阅（保持不变）
# ==========================================================================
class ToolPayloadHtmlGenerator:
    @classmethod
    def _safe_json(cls, value) -> str:
        try:
            return json.dumps(value, option=json.OPT_INDENT_2, default=str).decode("utf-8")
        except Exception:
            return str(value)

    @classmethod
    def _field_summary(cls, arguments: Dict) -> str:
        if not isinstance(arguments, dict) or not arguments:
            return '<div class="field-empty">无参数</div>'
        high_risk = {
            "command",
            "cmd",
            "path",
            "file",
            "files",
            "content",
            "oldString",
            "newString",
            "edits",
            "tasks",
            "url",
            "query",
        }
        rows = []
        for k, v in arguments.items():
            vt = cls._safe_json(v) if isinstance(v, (dict, list)) else str(v)
            # 保留换行（CSS 限 3 行截断），不再压成一行长串；截断加长给多行展示留余量
            pv = vt if len(vt) <= 200 else vt[:200] + "…"
            # 徽标降噪：只标「重点」，普通参数不挂徽标（用户反馈样式杂乱）
            badge = '<span class="field-badge risk">重点</span>' if k in high_risk else ""
            rows.append(f"""<div class="field-row"><div class="field-top">
                <span class="field-key">{DiffHtmlGenerator.escape_html(str(k))}</span>{badge}</div>
                <div class="field-preview">{DiffHtmlGenerator.escape_html(pv)}</div></div>""")
        return "\n".join(rows)

    @classmethod
    def generate_html_report(
        cls, tool_name: str, tool_call_id: str = "", arguments: Dict | None = None, light: bool | None = None
    ) -> str:
        args = arguments or {}
        pa = cls._safe_json(args)
        ej = DiffHtmlGenerator.escape_html(pa)
        et = DiffHtmlGenerator.escape_html(tool_name or "unknown")
        ec = DiffHtmlGenerator.escape_html(tool_call_id or "")
        fr = cls._field_summary(args)
        if light is None:
            light = _detect_light_theme()
        payload_root_vars = (
            "--bg:#ffffff;--bg2:#f6f8fa;--bg3:#eaeef2;--border:#d0d7de;--text:#24292f;--text2:#57606a;--link:#0969da;--green:#1a7f37;--yellow:#9a6700;--red:#cf222e;--blue-bg:rgba(9,105,218,0.10);--yel-bg:rgba(154,103,0,0.15);--card-bg:rgba(0,0,0,0.02);--scroll-thumb:rgba(0,0,0,0.15)"
            if light
            else "--bg:#0d1117;--bg2:#161b22;--bg3:#1c2128;--border:#30363d;--text:#c9d1d9;--text2:#8b949e;--link:#58a6ff;--green:#3fb950;--yellow:#d29922;--red:#f85149;--blue-bg:rgba(31,111,235,0.15);--yel-bg:rgba(187,128,9,0.18);--card-bg:rgba(255,255,255,0.02);--scroll-thumb:rgba(255,255,255,0.12)"
        )
        return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"><title>工具调用参数预览</title>
<style>
*{{margin:0;padding:0;box-sizing:border-box}}
:root{{{payload_root_vars};--mono:'Consolas',monospace;--sans:-apple-system,sans-serif}}
body{{font-family:var(--sans);background:var(--bg);color:var(--text);height:100vh;overflow:hidden;font-size:12px}}
.ra{{display:flex;height:100vh}}
.sb{{width:320px;min-width:320px;background:var(--bg2);border-right:1px solid var(--border);display:flex;flex-direction:column;overflow:hidden}}
.sb-h{{padding:14px 16px;border-bottom:1px solid var(--border)}}
.eyebrow{{color:var(--text2);font-size:11px;text-transform:uppercase;letter-spacing:.5px;margin-bottom:6px}}
.tool-name{{color:var(--link);font-family:var(--mono);font-size:15px;overflow-wrap:anywhere}}
.call-id{{margin-top:8px;color:var(--text2);font-family:var(--mono);font-size:11px;overflow-wrap:anywhere}}
.sm{{padding:10px 16px;background:var(--bg3);color:var(--text2);border-bottom:1px solid var(--border)}}
.fl{{flex:1;overflow-y:auto;padding:10px}}
.field-row{{padding:10px;border:1px solid var(--border);border-radius:6px;background:var(--card-bg);margin-bottom:8px}}
.field-top{{display:flex;align-items:center;gap:8px;margin-bottom:6px}}
.field-key{{flex:1;color:var(--text);font-family:var(--mono);font-size:12px;overflow-wrap:anywhere}}
.field-badge{{padding:1px 6px;border-radius:10px;font-size:11px;flex-shrink:0}}
.field-badge.risk{{background:var(--yel-bg);color:var(--yellow)}}
.field-preview{{color:var(--text2);font-family:var(--mono);font-size:11px;line-height:1.5;overflow-wrap:anywhere;white-space:pre-wrap;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}}
.field-empty{{color:var(--text2);padding:16px}}
.ct{{flex:1;display:flex;flex-direction:column;overflow:hidden}}
.ch{{padding:10px 16px;background:var(--bg3);border-bottom:1px solid var(--border);display:flex;align-items:center;gap:10px}}
.ctt{{flex:1;color:var(--text);font-weight:600}}
.cbtn{{padding:4px 10px;background:transparent;border:1px solid var(--border);border-radius:4px;color:var(--text2);cursor:pointer;font-size:12px}}
.cbtn:hover{{border-color:var(--link);color:var(--link)}}
.jw{{flex:1;overflow:auto;background:var(--bg)}}
pre{{padding:16px;font-family:var(--mono);font-size:12px;line-height:1.55;white-space:pre-wrap;overflow-wrap:anywhere;color:var(--text)}}
.copied{{color:var(--green);margin-left:8px;display:none}}
::-webkit-scrollbar{{width:6px;height:6px}}
::-webkit-scrollbar-track{{background:transparent}}
::-webkit-scrollbar-thumb{{background:var(--scroll-thumb);border-radius:3px}}
</style></head><body>
<div class="ra"><aside class="sb"><div class="sb-h"><div class="eyebrow">工具调用请求</div>
<div class="tool-name">{et}</div><div class="call-id">{ec}</div></div>
<div class="sm">请确认参数符合预期后再允许执行。</div><div class="fl">{fr}</div></aside>
<main class="ct"><div class="ch"><div class="ctt">完整参数 JSON</div>
<button class="cbtn" onclick="cp()">复制</button><span class="copied" id="copied">已复制</span></div>
<div class="jw"><pre id="payload">{ej}</pre></div></main></div>
<script>function cp(){{var t=document.getElementById('payload').innerText;var ta=document.createElement('textarea');
ta.value=t;document.body.appendChild(ta);ta.select();document.execCommand('copy');document.body.removeChild(ta);
var tip=document.getElementById('copied');tip.style.display='inline';setTimeout(function(){{tip.style.display='none'}},1400);}}</script>
{PAYLOAD_CONTROLS}
</body></html>"""
