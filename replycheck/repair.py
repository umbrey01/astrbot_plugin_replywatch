"""修复层：把「可安全变换」的问题就地改掉。

三条铁律（缺一不可）：

1. **只做不产生新信息的变换** —— 删除、解码、补闭合可以；
   生成内容绝对不行（所以截断、空回复、拒答一律不修）。
2. **纯函数 + 幂等** —— 同一段文本反复修，结果不变；可单测、可回放。
3. **修完复检** —— 用修好的文本再跑一次判定；若引入了更严重的问题，
   放弃修复并返回原文。

每个修复器独立注册、独立开关：配置里 `repair: {check_id: true}` 才生效，
默认全关，因此插件默认仍是纯只读。
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, replace
from typing import Callable, Iterable

from .checks import CODE_BLOCK_RE, CQ_CODE_RE, ZERO_WIDTH
from .features import KAO_BRACKET, EMOJI, _is_kaomoji
from .model import EvalContext, Observation

RepairFn = Callable[[str], tuple[str, list[str]]]


@dataclass(frozen=True)
class Repairer:
    check_id: str
    priority: int          # 数字越小越先执行
    fn: RepairFn
    note: str = ""         # 人话说明，用于报告


REPAIRERS: dict[str, Repairer] = {}


def repairer(check_id: str, priority: int = 100, note: str = ""):
    def deco(fn: RepairFn) -> RepairFn:
        REPAIRERS[check_id] = Repairer(check_id, priority, fn, note)
        return fn
    return deco


@dataclass
class RepairOutcome:
    original: str
    text: str                 # 最终采用的文本（可能等于 original）
    actions: list[str]        # 实际执行的变换描述
    applied: list[str]        # 实际生效的 check_id
    skipped: list[str]        # 命中但无法修复的 check_id
    regression: bool          # 修复是否引入了新问题
    why: str = ""

    @property
    def changed(self) -> bool:
        return self.text != self.original


# ══════════════════════════════════════════════════════
# 通用工具
# ══════════════════════════════════════════════════════

def _outside_code(text: str, fn: RepairFn) -> tuple[str, list[str]]:
    """只对代码块之外的部分应用变换，代码块原样保留。"""
    parts: list[str] = []
    actions: list[str] = []
    pos = 0
    for m in CODE_BLOCK_RE.finditer(text):
        seg, acts = fn(text[pos:m.start()])
        parts.append(seg)
        actions.extend(acts)
        parts.append(m.group(0))
        pos = m.end()
    seg, acts = fn(text[pos:])
    parts.append(seg)
    actions.extend(acts)
    return "".join(parts), actions


# ══════════════════════════════════════════════════════
# 修复器：按优先级注册
# ══════════════════════════════════════════════════════

@repairer("thought_leak", 10, "删除 <thought> 之类的思考块")
def _fix_thought(text: str) -> tuple[str, list[str]]:
    pattern = re.compile(
        r"<(thought|thinking|analysis|reasoning|scratchpad)>.*?</\1>",
        re.IGNORECASE | re.DOTALL,
    )
    found = pattern.findall(text)
    if not found:
        return text, []
    return pattern.sub("", text), [f"删除 {len(found)} 段思考块"]


@repairer("role_marker_leak", 20, "去掉行首的角色标记")
def _fix_role_marker(text: str) -> tuple[str, list[str]]:
    pattern = re.compile(
        r"(?m)^\s*(用户|助手|Human|User|Assistant|System)\s*[:：]\s*")
    found = pattern.findall(text)
    if not found:
        return text, []
    return pattern.sub("", text), [f"去掉 {len(found)} 处角色标记"]


@repairer("escape_residue", 30, "还原子面量转义（代码块内不动）")
def _fix_escape(text: str) -> tuple[str, list[str]]:
    def _decode(seg: str) -> tuple[str, list[str]]:
        n = len(re.findall(r"\\[nrt]|\\u[0-9a-fA-F]{4}", seg))
        if not n:
            return seg, []
        seg = re.sub(r"\\u([0-9a-fA-F]{4})",
                     lambda m: chr(int(m.group(1), 16)), seg)
        seg = seg.replace("\\r", "").replace("\\n", "\n").replace("\\t", "\t")
        return seg, [f"还原 {n} 处转义字符"]

    return _outside_code(text, _decode)


@repairer("html_entity_residue", 40, "解码 HTML 实体（代码块内不动）")
def _fix_entity(text: str) -> tuple[str, list[str]]:
    def _unescape(seg: str) -> tuple[str, list[str]]:
        new = html.unescape(seg)
        if new == seg:
            return seg, []
        return new, ["解码 HTML 实体"]

    return _outside_code(text, _unescape)


@repairer("zero_width", 50, "删除零宽字符")
def _fix_zero_width(text: str) -> tuple[str, list[str]]:
    removed: dict[str, int] = {}
    for ch, name in ZERO_WIDTH.items():
        n = text.count(ch)
        if n:
            removed[name] = n
            text = text.replace(ch, "")
    if not removed:
        return text, []
    total = sum(removed.values())
    return text, [f"删除 {total} 个零宽字符"]


@repairer("cq_code", 60, "删除 CQ 码")
def _fix_cq_code(text: str) -> tuple[str, list[str]]:
    found = CQ_CODE_RE.findall(text)
    if not found:
        return text, []
    return CQ_CODE_RE.sub("", text), [f"删除 {len(found)} 个 CQ 码"]


@repairer("kaomoji_forbidden", 70, "删除颜文字")
def _fix_kaomoji(text: str) -> tuple[str, list[str]]:
    hits = [m.group(0) for m in KAO_BRACKET.finditer(text) if _is_kaomoji(m.group(0))]
    if not hits:
        return text, []

    def _drop(m: re.Match) -> str:
        return "" if _is_kaomoji(m.group(0)) else m.group(0)

    return KAO_BRACKET.sub(_drop, text), [f"删除 {len(hits)} 个颜文字"]


@repairer("emoji_bound", 80, "删除 emoji")
def _fix_emoji(text: str) -> tuple[str, list[str]]:
    found = [c for c in EMOJI.findall(text) if c not in ("\uFE0F", "\u200D")]
    if not found:
        return text, []
    new = EMOJI.sub("", text)
    return new, [f"删除 {len(found)} 个 emoji"]


@repairer("punct_flood", 90, "收敛连续标点")
def _fix_punct_flood(text: str) -> tuple[str, list[str]]:
    pattern = re.compile(r"([。！？!?.])\1{3,}")
    if not pattern.search(text):
        return text, []
    return pattern.sub(r"\1", text), ["收敛连续标点"]


@repairer("code_fence_unclosed", 100, "补上未闭合的代码块围栏")
def _fix_code_fence(text: str) -> tuple[str, list[str]]:
    if text.count("```") % 2 == 0:
        return text, []
    return text.rstrip() + "\n```", ["补上代码块闭合围栏"]


# ══════════════════════════════════════════════════════
# 执行与复检
# ══════════════════════════════════════════════════════

_RANK = {"unknown": 0, "pass": 1, "suspected": 2, "fail": 3}


def _enabled(check_id: str, rules: dict) -> bool:
    """每个修复功能独立开关。`repair: {"*": true}` 表示全开。"""
    cfg = rules.get("repair") or {}
    if not isinstance(cfg, dict):
        return False
    return bool(cfg.get(check_id, cfg.get("*", False)))


def apply_repairs(
    text: str,
    check_ids: Iterable[str],
    rules: dict,
) -> tuple[str, list[str], list[str]]:
    """按优先级执行已启用的修复。

    返回 (新文本, 动作描述, 实际生效的 check_id)。
    纯函数：不读 context、不写盘。
    """
    wanted = {cid for cid in check_ids if cid in REPAIRERS and _enabled(cid, rules)}
    if not wanted:
        return text, [], []

    actions: list[str] = []
    applied: list[str] = []
    current = text

    for spec in sorted(REPAIRERS.values(), key=lambda s: s.priority):
        if spec.check_id not in wanted:
            continue
        current, acts = spec.fn(current)
        if acts:
            actions.extend(acts)
            applied.append(spec.check_id)

    return current, actions, applied


def repair_and_verify(
    ctx: EvalContext,
    obs: Observation,
    rules: dict | None = None,
) -> RepairOutcome:
    """修复 + 复检。若修复引入了更严重的问题，放弃修复。"""
    from .evaluate import evaluate  # 延迟导入，避免循环依赖

    active_rules = ctx.rules if rules is None else rules
    hit_ids = [h.check_id for h in obs.hits]
    skipped = [cid for cid in hit_ids if cid not in REPAIRERS]

    new_text, actions, applied = apply_repairs(ctx.response_text, hit_ids, active_rules)
    if not actions:
        return RepairOutcome(ctx.response_text, ctx.response_text, [], [], skipped, False,
                             "无可执行的修复")

    # 复检：修复不能把问题变严重，也不能凭空增加命中
    new_obs = evaluate(replace(ctx, response_text=new_text))
    worse = _RANK[new_obs.verdict] > _RANK[obs.verdict]
    more_hits = len(new_obs.hits) > len(obs.hits)
    if worse or more_hits:
        return RepairOutcome(
            ctx.response_text, ctx.response_text, actions, [], skipped, True,
            f"修复后判定由 {obs.verdict} 变为 {new_obs.verdict}"
            f"（命中 {len(obs.hits)} → {len(new_obs.hits)}），已放弃",
        )

    return RepairOutcome(ctx.response_text, new_text, actions, applied, skipped, False)
