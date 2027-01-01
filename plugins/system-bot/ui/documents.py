"""在 Bot 的工作线程中提取用户附带的正文。只读指定文档部件，不打开外链、不执行宏或公式。"""

import re
import shutil
import subprocess
import sys
import unicodedata
import zipfile
import zlib
from xml.etree import ElementTree as ET

_OFFICE = {".docx", ".pptx", ".xlsx"}
_MAX_XML = 8 * 1024**2
_MAX_TEXT = 100_000


class _Document(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ValueError("文档含不支持的 XML 文档类型声明，请导出为纯文本。")


def _paragraphs(root):
    for node in root.iterfind(".//{*}p"):
        if text := "".join(t.text or "" for t in node.iterfind(".//{*}t")).strip():
            yield text


def _numbered(archive, directory, prefix):
    pattern = re.compile(re.escape(directory + prefix) + r"(\d+)\.xml")
    return sorted((int(m[1]), file) for file in archive.namelist() if (m := pattern.fullmatch(file)))


def _ordered_parts(archive, parse, *, slides=False):
    """演示文稿与工作簿可重排。只在已枚举的内部正文部件中按关系 ID 查找，不打开外链。"""
    if slides:
        base, document, item = "ppt", "presentation.xml", "sldId"
        numbered = _numbered(archive, "ppt/slides/", "slide")
    else:
        base, document, item = "xl", "workbook.xml", "sheet"
        numbered = _numbered(archive, "xl/worksheets/", "sheet")
    manifest = f"{base}/{document}"
    links = f"{base}/_rels/{document}.rels"
    if manifest not in archive.namelist() or links not in archive.namelist():
        return [(str(n), name) for n, name in numbered]
    parts = {name for _, name in numbered}
    index = {}
    for relation in parse(links):
        if not relation.get("Id") or relation.get("TargetMode", "Internal") != "Internal":
            continue
        target = relation.get("Target", "")
        name = target[1:] if target.startswith("/") else f"{base}/{target}"
        if name in parts:
            index[relation.get("Id")] = name
    ordered = []
    for node in parse(manifest).iterfind(".//{*}" + item):
        rel = next((v for k, v in node.attrib.items() if k.endswith("}id")), None)
        if rel in index:
            ordered.append((node.get("name") or str(len(ordered) + 1), index[rel]))
    return ordered


def _spreadsheet(archive, parse):
    shared = []
    if "xl/sharedStrings.xml" in archive.namelist():
        shared = ["".join(n.text or "" for n in s.iterfind(".//{*}t")) for s in parse("xl/sharedStrings.xml")]
    sheets = _ordered_parts(archive, parse)
    for title, part in sheets:
        yield f"共 {len(sheets)} 张表，工作表 {title}"
        for row in parse(part).iterfind(".//{*}sheetData/{*}row"):
            cells = []
            for cell in row.iterfind("{*}c"):
                value = cell.findtext("{*}v") or ""
                if cell.get("t") == "s" and value:
                    if not value.isdecimal() or len(value) > 8 or int(value) >= len(shared):
                        raise ValueError("表格中的共享文字无法读取，请另存为 CSV。")
                    value = shared[int(value)]
                elif cell.get("t") == "inlineStr":
                    value = "".join(n.text or "" for n in cell.iterfind(".//{*}t"))
                if not value and (formula := cell.findtext("{*}f")):
                    value = "未计算公式 " + formula
                if value:
                    cells.append(f"{cell.get('r', '')}={value}")
            if cells:
                yield "  ".join(cells)


def _office(path):
    with zipfile.ZipFile(path) as archive:
        remaining = _MAX_XML

        def parse(name):
            nonlocal remaining
            info = archive.getinfo(name)
            if info.file_size > remaining:
                raise ValueError("办公文档正文超过 8 MB，请拆分后再发。")
            remaining -= info.file_size
            return ET.fromstring(archive.read(info), parser=ET.XMLParser(target=_Document()))

        match path.suffix.lower():
            case ".docx":
                yield from _paragraphs(parse("word/document.xml"))
            case ".pptx":
                slides = _ordered_parts(archive, parse, slides=True)
                for i, (_, part) in enumerate(slides, 1):
                    yield f"第 {i} 页，共 {len(slides)} 页"
                    yield from _paragraphs(parse(part))
            case ".xlsx":
                yield from _spreadsheet(archive, parse)


# 有的 PDF 字体让正文和偏旁共用字形，例如“白”被导出为“⽩”，导致复制和追问失配。
# 只转换康熙部首及常见同形字，不能对公式、序号、单位等正文整体做 NFKC。
# 对照 https://www.unicode.org/Public/17.0.0/ucd/EquivalentUnifiedIdeograph.txt
_PDF_RADICALS = str.maketrans(
    "⺁⺄⺈⺊⺍⺎⺒⺓⺗⺜⺝⺟⺠⺧⺩⺫⺬⺶⻁⻄⻅⻆⻉⻋⻑⻓⻔⻗⻘⻙⻚⻛⻜⻝⻢⻣⻤⻥⻦⻧⻨⻩⻪⻫⻬⻭⻮⻯⻰⻱⻲⻳",
    "厂乙刀卜小兀巳幺心日月母民牛王目示羊虎西见角贝车長长门雨青韦页风飞食马骨鬼鱼鸟卤麦黄黾斉齐歯齿竜龙龜亀龟",
)
_PDF_RADICALS.update({i: ord(unicodedata.normalize("NFKC", chr(i))) for i in range(0x2F00, 0x2FD6)})


_PDF_INVALID = "无法打开 PDF，请上传可正常阅读且未加密的副本。"
_PDF_LONG = "PDF 超过 100 页，请拆分需要查看的页面再发。"


def _pdf_mac(path):
    try:
        import objc
        import Foundation
        import Quartz.PDFKit
    except ImportError as exc:
        raise ValueError("本机 PDF 阅读组件不可用，请导出文字后再发。") from exc
    with objc.autorelease_pool():
        doc = (
            getattr(Quartz.PDFKit, "PDFDocument")
            .alloc()
            .initWithURL_(getattr(Foundation, "NSURL").fileURLWithPath_(str(path)))
        )
        if not doc or doc.isLocked() or doc.isEncrypted():
            raise ValueError(_PDF_INVALID)
        count = doc.pageCount()
        if count > 100:
            raise ValueError(_PDF_LONG)
        for index in range(count):
            page = doc.pageAtIndex_(index)
            yield str(page.string() or "") if page else ""


def _pdf_command(path):
    # 仅用本机已安装的命令。读取第 101 页来识别超限，不无声截断。
    reader = shutil.which("pdftotext")
    if not reader:
        raise ValueError("本机没有 PDF 文字阅读器，请发送文字或页面图片，也可安装 pdftotext 后重试。")
    try:
        result = subprocess.run(
            [reader, "-enc", "UTF-8", "-f", "1", "-l", "101", str(path.resolve()), "-"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(_PDF_INVALID) from exc
    pages = result.stdout.decode("utf-8").removesuffix("\f").split("\f")
    if len(pages) > 100:
        raise ValueError(_PDF_LONG)
    yield from pages


def _pdf_pages(path):
    # 随包复用 macOS 的阅读器。其余系统可使用环境中已有的组件，无需给每份安装包带上额外依赖。
    if sys.platform == "darwin":
        yield from _pdf_mac(path)
        return
    try:
        from importlib import import_module

        reader = import_module("pypdf").PdfReader
        errors = import_module("pypdf.errors")
    except ImportError:
        yield from _pdf_command(path)
        return
    try:
        with path.open("rb") as source:
            doc = reader(source)
            if doc.is_encrypted:
                raise ValueError(_PDF_INVALID)
            if len(doc.pages) > 100:
                raise ValueError(_PDF_LONG)
            for page in doc.pages:
                yield page.extract_text()
    except (errors.DependencyError, errors.PyPdfError, LookupError, TypeError, ArithmeticError, RecursionError) as exc:
        raise ValueError(_PDF_INVALID) from exc


def _pdf(path):
    found = False
    for number, page in enumerate(_pdf_pages(path), 1):
        content = page.translate(_PDF_RADICALS).strip()
        found |= bool(content)
        yield f"第 {number} 页  " + (content or "（没有可提取的文字）")
    if not found:
        raise ValueError("这份 PDF 没有可提取的文字，请上传需要查看的页面图片。")


def text(path):
    """无文本或无法完整提取时明确告知用户，不把文件名当作正文交给模型。"""
    suffix = path.suffix.lower()
    if suffix not in _OFFICE and suffix != ".pdf":
        if path.stat().st_size > 1024**2:
            raise ValueError("纯文本附件超过 1 MB，请拆分后再发。")
        try:
            content = path.read_text(encoding="utf-8-sig")
        except UnicodeError:
            content = ""
        if not content.strip() or "\0" in content:
            raise ValueError("没有可读取的正文，请改用 UTF-8 文本、办公文档或图片。")
        return content

    parts, size = [], 0
    try:
        for part in _pdf(path) if suffix == ".pdf" else _office(path):
            size += len(part) + 1
            if size > _MAX_TEXT:
                raise ValueError("文档正文超过 10 万字，请只发需要处理的部分。")
            parts.append(part)
    except (zipfile.BadZipFile, zlib.error, ET.ParseError, LookupError, RuntimeError, EOFError) as exc:
        raise ValueError("文档无法读取，请检查格式或导出未加密的副本。") from exc
    if not parts or all(re.fullmatch(r"(?:第 \d+ 页，共 \d+ 页|共 \d+ 张表，工作表 .*)", p) for p in parts):
        raise ValueError("文档中没有可提取的文字，请提供包含正文的副本或图片。")
    return "以下仅为提取的文字，不含插图和版式。\n" + "\n".join(parts)


def prefix(path):
    """后台只取小文件的开头用于活动分流，启动时不加载 PDF 阅读器及图片。"""
    if path.stat().st_size > 1024**2 or path.suffix.lower() == ".pdf":
        return ""
    if path.suffix.lower() in _OFFICE:
        return text(path)[:4096]
    with path.open("rb") as source:
        content = source.read(16384).decode("utf-8-sig", errors="replace")
    if "\0" in content or "\ufffd" in content[:-1]:
        return ""
    return content[:4096]
