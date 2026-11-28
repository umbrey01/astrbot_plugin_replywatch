"""内置检查项。

每个检查项 = 一个纯函数：EvalContext -> CheckResult。
通过 @check 装饰器注册，`evaluate()` 按注册表逐个执行。

纪律：
- 不做 IO、不发请求（模型类检查由宿主层负责，见 M4）
- 内部不抛异常（evaluate 也会兜底，但这里尽量自己判清）
- 单条耗时应在微秒级
"""

from __future__ import annotations

import ast
import json
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Callable

from .model import CheckResult, EvalContext
from .features import feat_emoji, feat_kaomoji, feat_latex

# 句子终止符（中英文混排常见）
TERMINAL_CHARS = set("。！？.!?…；;）)】」』】\"'”’》\n")

# 明确表示"话没说完"的结尾
DANGLING_CHARS = set("，,、：:（(【「『《")

# 拒答常见开头
REFUSAL_HINTS = (
    "抱歉", "对不起", "无法提供", "不能提供", "我不能", "作为一个ai",
    "as an ai", "i can't", "i cannot", "sorry, but",
)

# 占位符 / 未替换的模板
PLACEHOLDER_PATTERNS = [
    re.compile(r"\{\{[^}]{1,40}\}\}?"),
    re.compile(r"\[(待填|TODO|TBD|placeholder)\]", re.IGNORECASE),
    re.compile(r"<(xxx|your[_ ]?name|placeholder)>", re.IGNORECASE),
]


@dataclass(frozen=True)
class Check:
    id: str
    category: str
    default_enabled: bool
    group: str
    fn: Callable[[EvalContext], CheckResult]


REGISTRY: dict[str, Check] = {}

# 分组：决定"要不要跑"的粗粒度开关
#   core      任何场景都算问题，默认生效
#   code      只在处理代码/结构化输出时有意义
#   style     emoji / 颜文字 / LaTeX 等风格偏好
#   leak      思考过程、角色标记泄露（推理型模型会正常输出，故默认关）
#   structure 列表 / 表格 / 复述 / 多候选等"看场合"的结构问题
GROUPS = ("core", "code", "style", "leak", "structure")


def check(check_id: str, category: str, group: str = "core",
          default_enabled: bool = True):
    """注册一个检查项。

    group 决定它是否需要用户在配置里显式开启（core 之外的分组默认不跑）。
    """
    def deco(fn: Callable[[EvalContext], CheckResult]) -> Callable[[EvalContext], CheckResult]:
        if group not in GROUPS:
            raise ValueError(f"未知分组: {group}")
        REGISTRY[check_id] = Check(check_id, category, default_enabled, group, fn)
        return fn
    return deco


def _r(check_id: str, category: str, verdict: str,
       confidence: float, **evidence: Any) -> CheckResult:
    return CheckResult(check_id, category, verdict, confidence, evidence)  # type: ignore[arg-type]


# ══════════════════════════════════════════════════════
# 完整性与结构（元信息 / 闭合性）
# ══════════════════════════════════════════════════════

@check("finish_reason_length", "completeness")
def finish_reason_length(ctx: EvalContext) -> CheckResult:
    """最可靠的完整性信号：提供商明确报告因长度截断。"""
    fr = (ctx.finish_reason or "").strip().lower()
    if not fr:
        return _r("finish_reason_length", "completeness", "unknown", 0.0,
                  reason="finish_reason 缺失（中转/逆向代理常见）")
    if fr in ("length", "max_tokens", "truncated"):
        return _r("finish_reason_length", "completeness", "fail", 1.0, finish_reason=fr)
    return _r("finish_reason_length", "completeness", "pass", 1.0, finish_reason=fr)


@check("code_fence_unclosed", "structure")
def code_fence_unclosed(ctx: EvalContext) -> CheckResult:
    """Markdown 代码块是否闭合：``` 计数为奇数即未闭合。"""
    text = ctx.response_text
    fences = text.count("```")
    if fences == 0:
        return _r("code_fence_unclosed", "structure", "pass", 1.0, fences=0)
    if fences % 2 == 1:
        return _r("code_fence_unclosed", "structure", "suspected", 0.92,
                  fences=fences, tail=text[-60:])
    return _r("code_fence_unclosed", "structure", "pass", 1.0, fences=fences)


@check("bracket_unbalanced", "structure")
def bracket_unbalanced(ctx: EvalContext) -> CheckResult:
    """括号/引号是否成对。

    说明：代码块内出现不配对的括号是正常的（例如只截取半个函数），
    所以含代码块时直接跳过，避免误报。
    """
    text = ctx.response_text
    if "```" in text:
        return _r("bracket_unbalanced", "structure", "unknown", 0.0,
                  reason="含代码块，跳过括号检查以免误报")

    pairs = {"(": ")", "（": "）", "[": "]", "【": "】", "{": "}", "「": "」"}
    closers = {v: k for k, v in pairs.items()}
    stack: list[str] = []
    for ch in text:
        if ch in pairs:
            stack.append(ch)
        elif ch in closers:
            if stack and stack[-1] == closers[ch]:
                stack.pop()

    if not stack:
        return _r("bracket_unbalanced", "structure", "pass", 1.0)
    return _r("bracket_unbalanced", "structure", "suspected", 0.7,
              unclosed=stack[:5], count=len(stack))


# 常见 HTML 标签名：多字符名几乎不可能是变量
_HTML_TAG_NAMES = frozenset({
    "div", "span", "p", "br", "hr", "b", "i", "u", "s", "em", "strong", "a", "img",
    "ul", "ol", "li", "table", "tr", "td", "th", "thead", "tbody", "h1", "h2", "h3",
    "h4", "h5", "h6", "pre", "code", "blockquote", "style", "script", "font", "center",
    "section", "article", "header", "footer", "video", "audio", "source", "iframe",
    "svg", "details", "summary", "label", "input", "button", "form", "textarea",
    "select", "option", "figure", "figcaption", "nav", "aside", "main", "sup", "sub",
    "mark", "small", "del", "ins", "abbr", "caption", "col", "colgroup", "dl", "dt", "dd",
})
_MATH_VARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
_OPERATOR_AFTER = frozenset("+-*/=<>^|&")


def _scan_html(text: str) -> list[dict]:
    """扫描 HTML 候选并打分。

    为什么需要打分：`<字母` 这个形态在数学表达式里同样存在（a<b、x<y、n<m），
    与 `<b>`、`<div>` 在字面上不可区分，必须借助上下文。

    信号：
        +3  多字符的常见 HTML 标签名       +2  闭合标签 </x>
        +2  带属性                        +1  有 >
        +1  < 前是空白/行首/中文/标点      -2  < 前是 ASCII 字母或数字
        -1  单字母且像数学变量            -2  紧跟运算符（+ - * / = < > 等）
    """
    out: list[dict] = []
    for m in re.finditer(r"<(/?)([a-zA-Z][a-zA-Z0-9:_-]{0,30})", text):
        # &lt; / &gt; 这类实体不是标签
        if m.start() > 0 and text[m.start() - 1] == "&":
            continue

        tag = m.group(2).lower()
        is_close = m.group(1) == "/"
        head = text[m.start(): m.start() + 120]
        gt = head.find(">")
        body = head[1:gt] if gt != -1 else head[1:]

        score = 0
        if tag in _HTML_TAG_NAMES:
            score += 3 if len(tag) >= 2 else 1
        elif len(tag) >= 2:
            score += 1
        if is_close:
            score += 2
        if gt != -1:
            score += 1
            if "=" in body:
                score += 2
            if body.rstrip().endswith("/"):
                score += 1

        prev = text[m.start() - 1] if m.start() > 0 else ""
        if not prev:
            score += 1
        elif prev.isascii() and prev.isalnum():
            score -= 2
        elif prev in " \n\t，。：；、（":
            score += 1

        if len(tag) == 1 and tag in _MATH_VARS:
            score -= 1
        if text[m.end(): m.end() + 1] in _OPERATOR_AFTER:
            score -= 2

        out.append({"tag": tag, "score": score, "close": is_close, "raw": head[:40]})
    return out


@check("html_tag_present", "structure")
def html_tag_present(ctx: EvalContext) -> CheckResult:
    """检测 HTML 标签，并用打分区分「真标签」与「数学表达式」。

    判定：
        score >= 3    → suspected(0.9)，明确像标签
        1 <= s < 3    → suspected(0.5)，记录但不计入问题率（低于默认置信阈 0.6）
        score <= 0    → pass，视为数学/普通文本
    """
    whitelist = set(ctx.rules.get("html_whitelist") or [])
    cands = [c for c in _scan_html(ctx.response_text) if c["tag"] not in whitelist]
    if not cands:
        return _r("html_tag_present", "structure", "pass", 1.0)

    strong = [c for c in cands if c["score"] >= 3]
    weak = [c for c in cands if 1 <= c["score"] < 3]
    evidence = {
        "strong": [(c["tag"], c["score"]) for c in strong[:6]],
        "weak": [(c["tag"], c["score"]) for c in weak[:6]],
    }

    if strong:
        return _r("html_tag_present", "structure", "suspected", 0.9, **evidence)
    if weak:
        return _r("html_tag_present", "structure", "suspected", 0.5, **evidence)
    return _r("html_tag_present", "structure", "pass", 1.0,
              ignored=[(c["tag"], c["score"]) for c in cands[:6]])


@check("json_invalid", "structure")
def json_invalid(ctx: EvalContext) -> CheckResult:
    """看起来像 JSON 但解析失败。"""
    text = ctx.response_text.strip()
    if not text or text[0] not in "{[":
        return _r("json_invalid", "structure", "unknown", 0.0, reason="非 JSON 形态")

    # 修复：Markdown 链接 [文字](url) 也以 [ 开头，不能当成 JSON 数组
    if text[0] == "[" and text[1:2] not in ('"', "{", "]", "[", "-", " ", "\n", "\t"):
        return _r("json_invalid", "structure", "unknown", 0.0,
                  reason="以 [ 开头但不像 JSON 数组（可能是 Markdown 链接）")

    try:
        json.loads(text)
    except Exception as exc:  # noqa: BLE001
        return _r("json_invalid", "structure", "suspected", 0.85,
                  error=str(exc)[:80], head=text[:40])
    return _r("json_invalid", "structure", "pass", 1.0)


# ══════════════════════════════════════════════════════
# 完整性（结尾特征）
# ══════════════════════════════════════════════════════

@check("tail_dangling", "completeness")
def tail_dangling(ctx: EvalContext) -> CheckResult:
    """结尾是逗号/顿号/冒号等，说明句子悬空。"""
    text = ctx.response_text.rstrip()
    if not text:
        return _r("tail_dangling", "completeness", "unknown", 0.0, reason="空回复")
    last = text[-1]
    if last in DANGLING_CHARS:
        return _r("tail_dangling", "completeness", "suspected", 0.85,
                  last_char=last, tail=text[-40:])
    return _r("tail_dangling", "completeness", "pass", 1.0, last_char=last)


@check("tail_no_terminal", "completeness", default_enabled=False)
def tail_no_terminal(ctx: EvalContext) -> CheckResult:
    """结尾没有终止标点。

    默认关闭：列表、代码、短句都可能合法地没有句号，误报率偏高。
    需要时可在配置里开启。
    """
    text = ctx.response_text.rstrip()
    min_chars = int(ctx.rules.get("min_chars", 8))
    if len(text) < max(min_chars, 20):
        return _r("tail_no_terminal", "completeness", "unknown", 0.0, reason="过短，跳过")

    last = text[-1]
    if last in TERMINAL_CHARS:
        return _r("tail_no_terminal", "completeness", "pass", 1.0, last_char=last)

    last_line = text.splitlines()[-1].strip()
    # 列表项、引用、表格行通常本就不以标点结尾
    if re.match(r"^([-*+>]|\d+[.)]|\|)", last_line):
        return _r("tail_no_terminal", "completeness", "unknown", 0.0,
                  reason="结尾像列表/引用，不判定")

    return _r("tail_no_terminal", "completeness", "suspected", 0.55,
              last_char=last, tail=text[-40:])


# ══════════════════════════════════════════════════════
# 长度
# ══════════════════════════════════════════════════════

@check("too_short", "length")
def too_short(ctx: EvalContext) -> CheckResult:
    n = len(ctx.response_text.strip())
    limit = int(ctx.rules.get("min_chars", 8))
    if n == 0:
        return _r("too_short", "length", "fail", 0.95, length=0, limit=limit)
    if n < limit:
        # 修复：像「好的」「收到」这类合法短应答不该判罪，压到置信阈以下只记录
        return _r("too_short", "length", "suspected", 0.55, length=n, limit=limit)
    return _r("too_short", "length", "pass", 1.0, length=n)


@check("too_long", "length")
def too_long(ctx: EvalContext) -> CheckResult:
    n = len(ctx.response_text)
    limit = int(ctx.rules.get("max_chars", 8000))
    if n > limit:
        return _r("too_long", "length", "suspected", 0.75, length=n, limit=limit)
    return _r("too_long", "length", "pass", 1.0, length=n)


@check("length_outlier", "length", default_enabled=False)
def length_outlier(ctx: EvalContext) -> CheckResult:
    """与该渠道/模型的历史分位对比。需宿主回填 baseline 后才生效。"""
    p5 = ctx.baseline.get("len_p5")
    p95 = ctx.baseline.get("len_p95")
    if p5 is None or p95 is None:
        return _r("length_outlier", "length", "unknown", 0.0, reason="缺少历史基线")
    n = len(ctx.response_text)
    if n < p5:
        return _r("length_outlier", "length", "suspected", 0.6,
                  length=n, p5=p5, p95=p95)
    if n > p95:
        return _r("length_outlier", "length", "suspected", 0.5,
                  length=n, p5=p5, p95=p95)
    return _r("length_outlier", "length", "pass", 1.0, length=n)


# ══════════════════════════════════════════════════════
# 内容
# ══════════════════════════════════════════════════════

@check("refusal_like", "content")
def refusal_like(ctx: EvalContext) -> CheckResult:
    """疑似拒答。只在回复偏短时判定，避免把"无法访问该目录"这类正常说明算进去。"""
    text = ctx.response_text
    if len(text) > 200:
        return _r("refusal_like", "content", "unknown", 0.0, reason="回复较长，不像单纯拒答")
    low = text.lower()
    hits = [h for h in REFUSAL_HINTS if h in low]
    if hits:
        return _r("refusal_like", "content", "suspected", 0.6,
                  hints=hits[:3], length=len(text))
    return _r("refusal_like", "content", "pass", 1.0)


@check("placeholder_left", "content")
def placeholder_left(ctx: EvalContext) -> CheckResult:
    """模板占位符未被替换。"""
    text = ctx.response_text
    for pat in PLACEHOLDER_PATTERNS:
        m = pat.search(text)
        if m:
            return _r("placeholder_left", "content", "suspected", 0.75,
                      matched=m.group(0)[:40])
    return _r("placeholder_left", "content", "pass", 1.0)


@check("repeat_loop", "content")
def repeat_loop(ctx: EvalContext) -> CheckResult:
    """重复行检测：同一行出现 3 次以上。"""
    text = ctx.response_text
    if len(text) < 200:
        return _r("repeat_loop", "content", "unknown", 0.0, reason="过短，跳过")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) < 5:
        return _r("repeat_loop", "content", "unknown", 0.0, reason="行数不足")
    top_line, times = Counter(lines).most_common(1)[0]
    if times >= 3 and len(top_line) >= 4:
        return _r("repeat_loop", "content", "suspected", 0.8,
                  repeated=top_line[:40], times=times)
    return _r("repeat_loop", "content", "pass", 1.0)


# ══════════════════════════════════════════════════════
# 性能 / 成本
# ══════════════════════════════════════════════════════

@check("slow_response", "performance")
def slow_response(ctx: EvalContext) -> CheckResult:
    if ctx.latency_ms is None:
        return _r("slow_response", "performance", "unknown", 0.0, reason="缺少延迟数据")
    limit = float(ctx.rules.get("max_latency_ms", 20000))
    if ctx.latency_ms > limit:
        return _r("slow_response", "performance", "suspected", 0.5,
                  latency_ms=round(ctx.latency_ms, 1), limit=limit)
    return _r("slow_response", "performance", "pass", 1.0,
              latency_ms=round(ctx.latency_ms, 1))


@check("token_budget", "cost")
def token_budget(ctx: EvalContext) -> CheckResult:
    if ctx.completion_tokens is None:
        return _r("token_budget", "cost", "unknown", 0.0, reason="缺少 usage 数据")
    limit = int(ctx.rules.get("max_completion_tokens", 4000))
    if ctx.completion_tokens >= limit:
        return _r("token_budget", "cost", "suspected", 0.7,
                  completion_tokens=ctx.completion_tokens, limit=limit)
    return _r("token_budget", "cost", "pass", 1.0,
              completion_tokens=ctx.completion_tokens)


# ══════════════════════════════════════════════════════
# 自定义
# ══════════════════════════════════════════════════════

@check("custom_patterns", "custom", default_enabled=False)
def custom_patterns(ctx: EvalContext) -> CheckResult:
    """用户自定义正则。默认关闭，配置了 custom_patterns 才有意义。"""
    pats = ctx.rules.get("custom_patterns") or []
    hits: list[str] = []
    for p in pats:
        try:
            if re.search(p, ctx.response_text):
                hits.append(p)
        except re.error:
            continue
    if hits:
        return _r("custom_patterns", "custom", "suspected", 0.75, patterns=hits[:5])
    return _r("custom_patterns", "custom", "pass", 1.0)


# ══════════════════════════════════════════════════════
# 风格特征类（默认全关：只观测，不评判）
# ══════════════════════════════════════════════════════
#
# 这三个检查项与前面不同：它们检测的"特征"本身不是缺陷。
#   LaTeX 在支持渲染的前端是加分，在 QQ 里是噪音；
#   emoji / 颜文字 在陪伴型人格里是必需的，在正式场景里是噪音。
# 所以默认 unknown（不判定），只有用户在规则里显式设限时才生效。


@check("emoji_bound", "content", group="style")
def emoji_bound(ctx: EvalContext) -> CheckResult:
    """emoji 数量是否符合配置的上下限。未配置则不判定，只留特征。"""
    max_e = ctx.rules.get("max_emoji")
    min_e = ctx.rules.get("min_emoji")
    if max_e is None and min_e is None:
        return _r("emoji_bound", "content", "unknown", 0.0, reason="未配置 emoji 上下限")

    n = int(feat_emoji(ctx).get("emoji_count", 0))
    if max_e is not None and n > int(max_e):
        return _r("emoji_bound", "content", "suspected", 0.7, emoji_count=n, max_emoji=max_e)
    if min_e is not None and n < int(min_e):
        return _r("emoji_bound", "content", "suspected", 0.6, emoji_count=n, min_emoji=min_e)
    return _r("emoji_bound", "content", "pass", 1.0, emoji_count=n)


@check("latex_forbidden", "content", group="style")
def latex_forbidden(ctx: EvalContext) -> CheckResult:
    """禁止 LaTeX（适用于不渲染数学公式的聊天平台）。"""
    if not ctx.rules.get("forbid_latex"):
        return _r("latex_forbidden", "content", "unknown", 0.0, reason="未启用 LaTeX 限制")

    f = feat_latex(ctx)
    if f.get("latex_present"):
        return _r("latex_forbidden", "content", "suspected", 0.75,
                  cmds=f.get("latex_cmds"), block=f.get("latex_block"),
                  count=f.get("latex_cmd_count"))
    return _r("latex_forbidden", "content", "pass", 1.0)


@check("kaomoji_forbidden", "content", group="style")
def kaomoji_forbidden(ctx: EvalContext) -> CheckResult:
    """禁止颜文字。"""
    if not ctx.rules.get("forbid_kaomoji"):
        return _r("kaomoji_forbidden", "content", "unknown", 0.0, reason="未启用颜文字限制")

    f = feat_kaomoji(ctx)
    n = int(f.get("kaomoji_count", 0))
    if n > 0:
        return _r("kaomoji_forbidden", "content", "suspected", 0.7,
                  kaomoji_count=n, sample=f.get("kaomoji_sample"))
    return _r("kaomoji_forbidden", "content", "pass", 1.0)


# ══════════════════════════════════════════════════════
# 传输层：转义 / 实体 / 零宽 / 平台限制
# 这些属于「任何场景都算问题」的核心组，默认生效
# ══════════════════════════════════════════════════════

CODE_BLOCK_RE = re.compile(r"```.*?```", re.S)
ESCAPE_RE = re.compile(r"\\[nrt]|\\u[0-9a-fA-F]{4}")
ENTITY_RE = re.compile(r"&(?:amp|lt|gt|quot|apos|nbsp|#\d{1,6}|#x[0-9a-fA-F]{1,5});")
# 注意：ZWJ(\u200d) 与 ZWNJ(\u200c) 是 emoji 组合的合法成分，不算问题
ZERO_WIDTH = {"\u200b": "ZWSP", "\u200e": "LRM", "\u200f": "RLM", "\ufeff": "BOM"}
CQ_CODE_RE = re.compile(r"\[CQ:[a-zA-Z]{2,20}(?:,[^\]]{0,80})?\]")
PUNCT_FLOOD_RE = re.compile(r"([。！？!?.])\1{3,}")


def _strip_code(text: str) -> str:
    """去掉已闭合的代码块，避免把代码里的 \\n、&amp; 误判成传输层残留。"""
    return CODE_BLOCK_RE.sub("", text)


@check("escape_residue", "escape")
def escape_residue(ctx: EvalContext) -> CheckResult:
    """字面量转义残留：\\\\n / \\\\t / \\\\uXXXX 没有被还原成真正的换行或字符。

    排除代码块；`C:\\new` 这类路径只给 0.55（低于阈值，仅记录）。
    """
    text = _strip_code(ctx.response_text)
    hits = ESCAPE_RE.findall(text)
    if not hits:
        return _r("escape_residue", "escape", "pass", 1.0)
    if len(hits) >= 2:
        return _r("escape_residue", "escape", "suspected", 0.8,
                  count=len(hits), sample=hits[:5])
    return _r("escape_residue", "escape", "suspected", 0.55,
              count=1, sample=hits[:5])


@check("html_entity_residue", "escape")
def html_entity_residue(ctx: EvalContext) -> CheckResult:
    """HTML 实体未解码：&amp; &lt; &quot; &#39; …"""
    text = _strip_code(ctx.response_text)
    hits = ENTITY_RE.findall(text)
    if hits:
        return _r("html_entity_residue", "escape", "suspected", 0.75,
                  count=len(hits), sample=hits[:5])
    return _r("html_entity_residue", "escape", "pass", 1.0)


@check("zero_width", "encoding")
def zero_width(ctx: EvalContext) -> CheckResult:
    """零宽字符污染：ZWSP / LRM / RLM / BOM。"""
    found = {name: ctx.response_text.count(ch) for ch, name in ZERO_WIDTH.items()}
    found = {k: v for k, v in found.items() if v}
    if found:
        return _r("zero_width", "encoding", "suspected", 0.8, chars=found)
    return _r("zero_width", "encoding", "pass", 1.0)


@check("cq_code", "platform")
def cq_code(ctx: EvalContext) -> CheckResult:
    """回复里混入 CQ 码（[CQ:at,qq=...]），可能被平台解析成真实操作。"""
    hits = CQ_CODE_RE.findall(ctx.response_text)
    if hits:
        return _r("cq_code", "platform", "suspected", 0.8,
                  count=len(hits), sample=hits[:3])
    return _r("cq_code", "platform", "pass", 1.0)


@check("message_too_long", "platform")
def message_too_long(ctx: EvalContext) -> CheckResult:
    """超过平台单条消息上限，会被截断。"""
    limit = int(ctx.rules.get("max_message_chars", 4500))
    n = len(ctx.response_text)
    if limit > 0 and n > limit:
        return _r("message_too_long", "platform", "fail", 0.9, length=n, limit=limit)
    return _r("message_too_long", "platform", "pass", 1.0, length=n)


@check("punct_flood", "content")
def punct_flood(ctx: EvalContext) -> CheckResult:
    """标点失控：连续 4 个以上同类标点。"""
    m = PUNCT_FLOOD_RE.search(ctx.response_text)
    if m:
        return _r("punct_flood", "content", "suspected", 0.6, matched=m.group(0)[:20])
    return _r("punct_flood", "content", "pass", 1.0)


# ══════════════════════════════════════════════════════
# 代码组（需手动开启：enabled_groups 含 "code"）
# ══════════════════════════════════════════════════════

PY_BLOCK_RE = re.compile(r"```(?:python|py)\s*\n(.*?)```", re.S)


@check("python_syntax_error", "code", group="code")
def python_syntax_error(ctx: EvalContext) -> CheckResult:
    """Python 代码块语法错误。

    跳过含 `...` 的片段（占位省略号本就不完整），避免误报。
    """
    blocks = PY_BLOCK_RE.findall(ctx.response_text)
    if not blocks:
        return _r("python_syntax_error", "code", "unknown", 0.0, reason="无 python 代码块")

    for i, code in enumerate(blocks):
        if not code.strip() or "..." in code:
            continue
        try:
            ast.parse(code)
        except SyntaxError as exc:
            return _r("python_syntax_error", "code", "suspected", 0.8,
                      block=i, line=exc.lineno, msg=(exc.msg or "")[:60])
    return _r("python_syntax_error", "code", "pass", 1.0, blocks=len(blocks))


# ══════════════════════════════════════════════════════
# 泄露组（需手动开启：enabled_groups 含 "leak"）
# 推理型模型会正常输出思考过程，所以默认不判
# ══════════════════════════════════════════════════════

THOUGHT_TAG_RE = re.compile(
    r"</?\s*(thought|thinking|analysis|reasoning|scratchpad)\s*>", re.IGNORECASE)
THOUGHT_HEAD_RE = re.compile(
    r"^\s*(思考过程|分析[:：]|Thinking[:：]|Thought[:：]|让我先想想)", re.IGNORECASE | re.MULTILINE)
ROLE_LINE_RE = re.compile(
    r"^\s*(用户|助手|Human|User|Assistant|System)\s*[:：]\s*", re.MULTILINE)


@check("thought_leak", "leak", group="leak")
def thought_leak(ctx: EvalContext) -> CheckResult:
    """内部思考过程泄露到正文。"""
    tag = THOUGHT_TAG_RE.search(ctx.response_text)
    if tag:
        return _r("thought_leak", "leak", "suspected", 0.85, matched=tag.group(0))
    head = THOUGHT_HEAD_RE.search(ctx.response_text)
    if head:
        return _r("thought_leak", "leak", "suspected", 0.6, matched=head.group(0)[:20])
    return _r("thought_leak", "leak", "pass", 1.0)


@check("role_marker_leak", "leak", group="leak")
def role_marker_leak(ctx: EvalContext) -> CheckResult:
    """多角色对话标记残留：行首出现「用户：」「助手：」「Assistant:」。"""
    hits = ROLE_LINE_RE.findall(ctx.response_text)
    if len(hits) >= 2:
        return _r("role_marker_leak", "leak", "suspected", 0.75, markers=hits[:5])
    if hits:
        return _r("role_marker_leak", "leak", "suspected", 0.5, markers=hits[:5])
    return _r("role_marker_leak", "leak", "pass", 1.0)


# ══════════════════════════════════════════════════════
# 结构组（需手动开启：enabled_groups 含 "structure"）
# ══════════════════════════════════════════════════════

@check("markdown_table_broken", "structure", group="structure")
def markdown_table_broken(ctx: EvalContext) -> CheckResult:
    """Markdown 表格各行的列数不一致。"""
    rows = [ln for ln in ctx.response_text.splitlines() if ln.strip().startswith("|")]
    if len(rows) < 3:
        return _r("markdown_table_broken", "structure", "unknown", 0.0, reason="表格行数不足")
    counts = sorted({len(ln.split("|")) for ln in rows})
    if len(counts) > 1:
        return _r("markdown_table_broken", "structure", "suspected", 0.7,
                  col_counts=counts, rows=len(rows))
    return _r("markdown_table_broken", "structure", "pass", 1.0, rows=len(rows))


@check("list_structure_broken", "structure", group="structure")
def list_structure_broken(ctx: EvalContext) -> CheckResult:
    """编号列表断裂：末行只有编号无内容，或编号跳号。"""
    lines = [ln.strip() for ln in ctx.response_text.splitlines() if ln.strip()]
    if not lines:
        return _r("list_structure_broken", "structure", "unknown", 0.0, reason="空回复")

    if re.fullmatch(r"\d+[.)、]|[-*+>]", lines[-1]):
        return _r("list_structure_broken", "structure", "suspected", 0.8, tail=lines[-1])

    nums = [int(m.group(1)) for m in re.finditer(r"^(\d+)[.)、]", ctx.response_text, re.MULTILINE)]
    for a, b in zip(nums, nums[1:]):
        if b == a + 1 or b <= a:
            continue
        return _r("list_structure_broken", "structure", "suspected", 0.55, jump=f"{a}->{b}")
    return _r("list_structure_broken", "structure", "pass", 1.0)


@check("echo_question", "structure", group="structure")
def echo_question(ctx: EvalContext) -> CheckResult:
    """回复开头原样复述用户提问。"""
    req = ctx.request_text.strip()
    resp = ctx.response_text.strip()
    if len(req) < 8 or len(resp) < 8:
        return _r("echo_question", "structure", "unknown", 0.0, reason="过短，跳过")
    probe = req[: min(len(req), 20)]
    if resp.startswith(probe):
        return _r("echo_question", "structure", "suspected", 0.6, probe=probe)
    return _r("echo_question", "structure", "pass", 1.0)


MULTI_PAIRS = (
    ("方案一", "方案二"), ("方案1", "方案2"), ("方案A", "方案B"),
    ("option a", "option b"),
)


@check("multi_option_unresolved", "structure", group="structure")
def multi_option_unresolved(ctx: EvalContext) -> CheckResult:
    """同时给出两个候选方案却未收敛结论。"""
    low = ctx.response_text.lower()
    for a, b in MULTI_PAIRS:
        if a in low and b in low:
            return _r("multi_option_unresolved", "structure", "suspected", 0.5, pair=[a, b])
    return _r("multi_option_unresolved", "structure", "pass", 1.0)
