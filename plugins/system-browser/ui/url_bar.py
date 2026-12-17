"""地址栏与外部链接共用的 URL 规范化。"""

import re

_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")
_LOCALHOST_RE = re.compile(r"^(localhost|127\.0\.0\.1|\[::1\])(:\d+)?(/.*)?$")
_IP_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}(:\d+)?(/.*)?$")
_DOMAIN_RE = re.compile(
    r"^([a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+"
    r"[a-zA-Z]{2,}(:\d+)?(/.*)?$"
)


def normalize_url(text: str) -> str:
    """将用户输入规范化为完整 URL

    - 已是完整 URL（含 scheme）→ 原样返回
    - localhost:8080 / 127.0.0.1:8080 → http:// 前缀
    - 裸域名 example.com → https:// 前缀
    - 其他（可能是搜索词）→ 返回 None 由调用方决定走搜索
    """
    text = text.strip()
    if not text:
        return ""

    if _SCHEME_RE.match(text):
        return text

    # 去掉多余空格（"localhost: 8080" → "localhost:8080"）
    text = text.replace(" ", "")

    if _LOCALHOST_RE.match(text) or _IP_RE.match(text):
        return f"http://{text}"

    if _DOMAIN_RE.match(text):
        return f"https://{text}"

    return ""  # 不是 URL，交给搜索


def is_blank_page(url: str) -> bool:
    """判断是否为空白起始页"""
    return url in ("", "about:blank")
