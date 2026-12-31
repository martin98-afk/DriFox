"""显式启用的供应商文件引用。只改发送副本，缓存限于本轮、同一端点和同一认证身份。"""

from __future__ import annotations

import base64
import hashlib
import time

import httpx
from loguru import logger


class ImageFiles:
    def __init__(self, client, url, headers, form, protocol):
        self.client = client
        self.url = url
        self.headers = headers
        self.form = form
        self.protocol = protocol
        self.refs = {}
        self.disabled = self.used = False

    @classmethod
    def for_route(cls, base, protocol, key, auth, model, client):
        if auth.get("authorization") != "Bearer " + key or auth.get("x-api-key", key) != key:
            return None
        if key.startswith("sk-ant-oat"):
            return None
        deepseek = (
            base
            in {
                "https://api.deepseek.com",
                "https://api.deepseek.com/v1",
                "https://api.deepseek.com/anthropic",
                "https://api.deepseek.com/anthropic/v1",
            }
            and model == "deepseek-flash"
        )
        messages = protocol == "anthropic_messages"
        if messages:
            if base not in ("https://api.anthropic.com", "https://api.anthropic.com/v1") and not (
                deepseek and "/anthropic" in base
            ):
                return None
            url = base.removesuffix("/v1") + "/v1/files"
            headers = {"x-api-key": key, "anthropic-version": "2023-06-01", "anthropic-beta": "files-api-2025-04-14"}
            form = {}
        elif (protocol == "openai_responses" and base == "https://api.openai.com/v1") or (
            deepseek and "/anthropic" not in base and protocol in ("openai_chat", "openai_responses")
        ):
            url = base + "/files"
            headers = {k: v for k, v in auth.items() if k in ("authorization", "openai-project", "openai-organization")}
            form = {"purpose": "user_data"}
        else:
            return None
        if deepseek or not messages:
            form.update({"expires_after[anchor]": "created_at", "expires_after[seconds]": "86400"})
        return cls(getattr(client, "_client", client), url, headers, form, protocol)

    def _reference(self, mime, data, control):
        digest = hashlib.sha256(data.encode("ascii")).digest()
        key = (mime, digest)
        if key in self.refs:
            control.file_stats["reused"] += 1
            return self.refs[key]
        raw = base64.b64decode(data, validate=True)
        started = time.monotonic()
        response = self.client.post(
            self.url,
            headers=self.headers,
            data=self.form,
            files={"file": ("image." + mime.split("/")[1], raw, mime)},
            timeout=min(control.remaining(), 30),
            follow_redirects=False,
        )
        control.file_stats["upload_ms"] += round((time.monotonic() - started) * 1000, 1)
        control.file_stats["bytes"] += len(raw)
        response.raise_for_status()
        info = response.json()
        file_id = info.get("id") if isinstance(info, dict) else None
        if not isinstance(file_id, str) or not file_id:
            raise ValueError("缺少文件 ID")
        self.refs[key] = file_id
        return file_id

    def _block(self, block, control):
        if not isinstance(block, dict):
            return block
        kind = block.get("type")
        if kind == "image" and isinstance(source := block.get("source"), dict) and source.get("type") == "base64":
            mime, data = source.get("media_type"), source.get("data")
        elif kind in ("image_url", "input_image"):
            image = block.get("image_url")
            uri = image.get("url") if isinstance(image, dict) else image
            if not isinstance(uri, str) or not uri.startswith("data:image/"):
                return block
            mime, _, data = uri[5:].partition(";base64,")
        else:
            return block
        if mime not in ("image/jpeg", "image/png", "image/gif", "image/webp") or not isinstance(data, str) or not data:
            return block
        ref = self._reference(mime, data, control)
        self.used = True
        if self.protocol == "anthropic_messages":
            return dict(block, source={"type": "file", "file_id": ref})
        if self.protocol == "openai_chat":
            return {"type": "file", "file_id": ref}
        return {**{k: v for k, v in block.items() if k != "image_url"}, "file_id": ref}

    def project(self, messages, control):
        self.used = False
        if self.disabled:
            return messages
        try:
            return [
                dict(m, content=[self._block(b, control) for b in m["content"]])
                if m.get("role") == "user" and isinstance(m.get("content"), list)
                else m
                for m in messages
            ]
        except (ValueError, httpx.HTTPError) as exc:
            control.remaining()
            self.disabled = True
            self.used = False
            logger.info("[ImageFiles] 本轮回退内联图片 {}", type(exc).__name__)
            return messages
