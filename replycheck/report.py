"""排版：把聚合结果渲染成"聊天窗口友好"的纯文本。

为什么要单独一层：
- 聊天平台不支持 Markdown 表格，竖线会显示成一堆符号
- 消息有长度限制，需要截断
- 同一份数据将来可能要渲染成 Markdown / HTML，所以渲染与统计分离
"""

from __future__ import annotations

from typing import Any


def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


# 分组维度的中文标签，避免统计输出里出现英文键名
_GROUP_LABELS = {
    "route": "渠道",
    "model": "模型",
    "platform": "平台",
    "persona": "人格",
}


def render_summary(
    agg: dict[str, Any],
    title: str = "回复观测",
    max_lines: int = 15,
    prefix: str = "",
) -> str:
    """渲染概览。行数超限时截断并提示。

    不硬编码 emoji：终端 / 日志文件常用 GBK，emoji 会导致 UnicodeEncodeError。
    需要装饰时由调用方传入 prefix（例如聊天场景传 "📊 "）。
    """
    lines: list[str] = []

    total = agg.get("total", 0)
    confirmed = agg.get("confirmed", 0)
    problems = agg.get("problems", 0)
    suspected = max(0, problems - confirmed)

    lines.append(f"{prefix}{title}")
    lines.append(
        f"共 {total} 条 ｜ 确认 {confirmed} ｜ 疑似 {suspected} ｜ 问题率 {_pct(agg.get('rate', 0.0))}"
    )

    if total == 0:
        lines.append("（暂无记录）")
        return "\n".join(lines)

    groups = agg.get("by_group") or []
    if groups:
        lines.append("")
        label = _GROUP_LABELS.get(str(agg.get("group_by", "route")), "渠道")
        lines.append(f"按{label}分组")
        for g in groups:
            key = str(g.get("key", "?"))[:14]
            row = f" {key:<14} {g.get('n', 0):>4}  {_pct(g.get('rate', 0.0)):>6}"
            if not g.get("sample_ok", True):
                row += "  （样本不足，仅供参考）"
            lines.append(row)

    cats = agg.get("by_category") or []
    if cats:
        lines.append("")
        lines.append("问题分布")
        for i, (name, n) in enumerate(cats[:5], 1):
            lines.append(f" {i}. {name:<10} {n}")

    if len(lines) > max_lines:
        lines = lines[: max_lines - 1]
        lines.append("…（已截断，完整内容见记录文件）")

    return "\n".join(lines)


def render_detail(record: dict[str, Any], preview: int = 80) -> str:
    """渲染单条记录详情，供指令 /rw show 使用。"""
    lines: list[str] = []
    lines.append(f"记录 {record.get('ts', '?')}")
    lines.append(
        f"渠道 {record.get('route', '?')} ｜ 模型 {record.get('model', '?')} ｜ "
        f"结论 {record.get('verdict', '?')} ({record.get('confidence', 0):.2f})"
    )
    lines.append("")
    hits = record.get("hits") or []
    if not hits:
        lines.append("未命中任何检查项")
    else:
        for h in hits:
            lines.append(f"· {h.get('category', '?')} / {h.get('check', '?')} "
                         f"[{h.get('verdict', '?')} {h.get('confidence', 0):.2f}]")
            ev = h.get("evidence") or {}
            for k, v in list(ev.items())[:3]:
                lines.append(f"    {k}: {_truncate(str(v), preview)}")
    return "\n".join(lines)


def _truncate(text: str, n: int) -> str:
    text = text.replace("\n", " ⏎ ")
    return text if len(text) <= n else text[:n] + "…"
