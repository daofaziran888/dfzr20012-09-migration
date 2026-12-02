"""规范化序列化与摘要：规则版本证据的基础。

同一套规则定义无论在进程内还是落盘，都必须得到同一个摘要，
这样扫描报告、风险记录和修正建议引用的版本证据才可复核、可重放。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any


def canonical_json(obj: Any) -> str:
    """确定性 JSON 文本：键排序、无多余空白、非 ASCII 不转义。"""
    return json.dumps(
        obj,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def digest_obj(obj: Any) -> str:
    """对任意可 JSON 化对象计算 ``sha256:<hex>`` 摘要。"""
    return "sha256:" + sha256_hex(canonical_json(obj))


def short_digest(digest: str, length: int = 12) -> str:
    """把 ``sha256:abc...`` 压缩成可读短码 ``abcdef123456``。"""
    return digest.removeprefix("sha256:")[:length]
