"""规则：默认值、合并、校验。

设计原则：
1. 每一项都有保守的默认值 —— 用户不改配置也能跑
2. 用户配置只做"覆盖"，缺失项回落到默认值 —— 旧配置永远能跑
3. 所有数值都在这里夹紧，别处不再校验
"""

from __future__ import annotations

from typing import Any

DEFAULT_RULES: dict[str, Any] = {
    # —— 长度 ——
    "min_chars": 8,
    "max_chars": 8000,
    # —— 完整性 ——
    "report_min_confidence": 0.6,   # 低于此置信度的命中只记录，不计入"问题"
    # —— 结构 ——
    "html_whitelist": ["b", "i", "code", "br", "p"],
    # —— 性能 / 成本 ——
    "max_latency_ms": 20000,
    "max_completion_tokens": 4000,
    # —— 自定义 ——
    "custom_patterns": [],
    # —— 特征类开关（默认全关：只观测不评判） ——
    "max_emoji": None,        # None = 不限
    "min_emoji": None,        # None = 不限
    "forbid_latex": False,
    "forbid_kaomoji": False,
    # —— 平台 ——
    "max_message_chars": 4500,   # 超过会被平台截断（QQ 约 4500、TG 4096）
    # —— 分组开关：core 永远生效，其余需显式开启 ——
    "enabled_groups": [],        # 可填 code / style / leak / structure
    # —— 修复开关：默认全关（插件默认纯只读） ——
    "repair": {},                # {check_id: true}；{"*": true} 表示全开
    # —— 开关（留空表示用各检查项的 default_enabled） ——
    "disabled_checks": [],
}


def _as_int(v: Any, default: int, lo: int, hi: int) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(n, hi))


def _as_float(v: Any, default: float, lo: float, hi: float) -> float:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(n, hi))


def merge_rules(user: dict[str, Any] | None) -> dict[str, Any]:
    """把用户配置合并到默认值上，并夹紧数值。

    任何非法输入都回落到默认值，不抛异常 —— 配置文件写坏不该让插件崩。
    """
    rules = dict(DEFAULT_RULES)
    if isinstance(user, dict):
        for k, v in user.items():
            if k in rules or k in ("enabled_checks",):
                rules[k] = v

    rules["min_chars"] = _as_int(rules.get("min_chars"), 8, 0, 10000)
    rules["max_chars"] = _as_int(rules.get("max_chars"), 8000, 1, 2_000_000)
    if rules["min_chars"] > rules["max_chars"]:
        rules["min_chars"] = rules["max_chars"]
    rules["report_min_confidence"] = _as_float(rules.get("report_min_confidence"), 0.6, 0.0, 1.0)
    rules["max_latency_ms"] = _as_float(rules.get("max_latency_ms"), 20000, 1, 600000)
    rules["max_completion_tokens"] = _as_int(rules.get("max_completion_tokens"), 4000, 1, 200000)

    wl = rules.get("html_whitelist")
    rules["html_whitelist"] = [str(t).lower() for t in wl] if isinstance(wl, list) else ["b", "i", "code", "br", "p"]

    pats = rules.get("custom_patterns")
    rules["custom_patterns"] = [str(p) for p in pats] if isinstance(pats, list) else []

    dis = rules.get("disabled_checks")
    rules["disabled_checks"] = [str(c) for c in dis] if isinstance(dis, list) else []

    # 特征类开关：None 表示"不限制"，必须原样保留
    for key in ("max_emoji", "min_emoji"):
        v = rules.get(key)
        rules[key] = None if v is None else _as_int(v, 0, 0, 10000)
    for key in ("forbid_latex", "forbid_kaomoji"):
        rules[key] = bool(rules.get(key))

    rules["max_message_chars"] = _as_int(rules.get("max_message_chars"), 4500, 0, 100000)
    grp = rules.get("enabled_groups")
    rules["enabled_groups"] = [str(g) for g in grp] if isinstance(grp, list) else []

    # 修复开关：只保留布尔值，非字典一律视为"全关"
    rep = rules.get("repair")
    rules["repair"] = (
        {str(k): bool(v) for k, v in rep.items()} if isinstance(rep, dict) else {}
    )

    return rules
