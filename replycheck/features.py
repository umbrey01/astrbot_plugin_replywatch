"""特征提取（features）。

与 checks.py 的分工：
    checks   —— 判定：输出 verdict，影响"问题率"
    features —— 观测：输出数值/布尔，只记录，不影响"问题率"

为什么分开：
    LaTeX / emoji / 颜文字 这些"是不是问题"取决于平台与人格，
    不能默认当作缺陷。特征层只负责"有没有、有多少"，
    是否构成违规交给上层规则（见 checks.py 里的 *_bound / forbid_* 检查项）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

from .model import EvalContext

# ── LaTeX ─────────────────────────────────────────────
LATEX_CMD = re.compile(r"\\[a-zA-Z]{2,}")
LATEX_ENV = re.compile(r"\\begin\{[a-zA-Z*]{1,20}\}")
INLINE_DOLLAR = re.compile(r"(?<!\$)\$(?!\$)([^$\n]{1,300})\$(?!\$)")

# ── Emoji ─────────────────────────────────────────────
EMOJI = re.compile(
    "["
    "\U0001F300-\U0001FAFF"   # 图形符号
    "\U0001F000-\U0001F0FF"   # 麻将牌/扑克
    "\U0001F1E6-\U0001F1FF"   # 区域指示符（国旗）
    "\u2600-\u27BF"           # 杂项符号与装饰
    "\u2B00-\u2BFF"           # 箭头等
    "\uFE0F"                  # 变体选择符
    "\u200D"                  # 零宽连接符
    "]"
)

# ── 颜文字 ─────────────────────────────────────────────
KAO_BRACKET = re.compile(r"[(（\[【][^()（）\[\]【】\n\s]{2,20}[)）\]】]")


def _is_kaomoji(token: str) -> bool:
    """括号内以非文字符号为主才算颜文字，避免把「（重要）」算进去。"""
    inner = token[1:-1]
    if not inner:
        return False
    symbols = [c for c in inner if not c.isalnum() and c not in "，。、：；！？.,:;!?"]
    cjk = [c for c in inner if "\u4e00" <= c <= "\u9fff"]
    return len(symbols) >= 2 and len(cjk) <= 1 and len(symbols) / len(inner) >= 0.6


@dataclass(frozen=True)
class Feature:
    id: str
    fn: Callable[[EvalContext], dict[str, Any]]


FEATURES: dict[str, Feature] = {}


def feature(fid: str):
    def deco(fn: Callable[[EvalContext], dict[str, Any]]) -> Callable[[EvalContext], dict[str, Any]]:
        FEATURES[fid] = Feature(fid, fn)
        return fn
    return deco


@feature("latex")
def feat_latex(ctx: EvalContext) -> dict[str, Any]:
    """是否使用了 LaTeX 数学标记。"""
    text = ctx.response_text
    cmds = LATEX_CMD.findall(text)
    envs = LATEX_ENV.findall(text)
    blocks = text.count("$$")
    inline = INLINE_DOLLAR.findall(text)

    # 单美元也常用于价格，只在内部含反斜杠或数学符号时才计入
    mathy_inline = [
        s for s in inline
        if "\\" in s or any(ch in s for ch in "^_={}+*/")
    ]

    return {
        "latex_cmd_count": len(cmds),
        "latex_cmds": sorted(set(cmds))[:8],
        "latex_envs": sorted(set(envs))[:5],
        "latex_block": blocks >= 2,
        "latex_inline_mathy": len(mathy_inline),
        "latex_present": bool(cmds or envs or blocks >= 2 or mathy_inline),
    }


@feature("emoji")
def feat_emoji(ctx: EvalContext) -> dict[str, Any]:
    """emoji 数量与密度。"""
    text = ctx.response_text
    found = EMOJI.findall(text)
    # 去掉单独的变体选择符/零宽连接符，它们不是独立 emoji
    real = [c for c in found if c not in ("\uFE0F", "\u200D")]
    n = len(real)
    return {
        "emoji_count": n,
        "emoji_ratio": round(n / len(text), 4) if text else 0.0,
        "emoji_sample": "".join(real[:8]),
    }


@feature("kaomoji")
def feat_kaomoji(ctx: EvalContext) -> dict[str, Any]:
    """颜文字数量与样例。"""
    hits = [m.group(0) for m in KAO_BRACKET.finditer(ctx.response_text) if _is_kaomoji(m.group(0))]
    return {
        "kaomoji_count": len(hits),
        "kaomoji_sample": hits[:5],
    }


def extract(ctx: EvalContext) -> dict[str, Any]:
    """跑全部特征提取。任何单项出错只跳过该项，不影响其余。"""
    out: dict[str, Any] = {}
    for fid, spec in FEATURES.items():
        try:
            out[fid] = spec.fn(ctx)
        except Exception as exc:  # noqa: BLE001
            out[fid] = {"error": f"{type(exc).__name__}: {exc}"[:120]}
    return out
