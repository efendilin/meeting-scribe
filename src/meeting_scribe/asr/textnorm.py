"""文字正規化：OpenCC s2twp 轉台灣繁體，英文保持原樣。"""
from __future__ import annotations

import re
from functools import lru_cache

_WS = re.compile(r"\s+")
_CJK = r"[㐀-鿿豈-﫿]"
# 半形標點緊鄰中文字時轉全形；英文、數字間（8.5、3,000、Q&A: ...）不動
_HALF_PUNCT = re.compile(rf"(?<={_CJK})\s*([,?!:;])\s*|\s*([,?!:;])\s*(?={_CJK})")
_FULL = {",": "，", "?": "？", "!": "！", ":": "：", ";": "；"}


@lru_cache(maxsize=1)
def _converter():
    from opencc import OpenCC

    return OpenCC("s2twp")


def to_traditional(text: str) -> str:
    return _converter().convert(text)


def normalize(text: str) -> str:
    text = _WS.sub(" ", text).strip()
    if not text:
        return text
    text = to_traditional(text)
    return _HALF_PUNCT.sub(lambda m: _FULL[m.group(1) or m.group(2)], text)
