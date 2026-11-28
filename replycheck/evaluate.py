"""编排：跑遍注册表里的检查项，合并成一条 Observation。

合并规则（不设"主检查项"，全部平等）：
    fail      > suspected > pass > unknown
    置信度取命中项里的最大值
    低于 report_min_confidence 的 suspected 只记录、不计为"问题"
"""

from __future__ import annotations

from typing import Any

from . import checks as _checks
from . import features as _features
from .model import CheckResult, EvalContext, Observation

_STRENGTH = {"unknown": 0, "pass": 1, "suspected": 2, "fail": 3}


def _enabled(check_id: str, group: str, default_enabled: bool, rules: dict[str, Any]) -> bool:
    """是否执行该检查项。

    优先级：
        1. disabled_checks 里点名 → 关闭（最高优先级）
        2. enabled_checks 非空 → 只跑白名单里的
        3. core 分组 → 看各自的 default_enabled
        4. 其他分组 → 必须出现在 enabled_groups 里才跑
    """
    if check_id in (rules.get("disabled_checks") or []):
        return False

    allow = rules.get("enabled_checks")
    if isinstance(allow, list) and allow:
        return check_id in allow

    if group == "core":
        return default_enabled
    return group in (rules.get("enabled_groups") or [])


def evaluate(ctx: EvalContext) -> Observation:
    """对一次交互做全量检查，返回观测记录。"""
    results: list[CheckResult] = []

    for check_id, spec in _checks.REGISTRY.items():
        if not _enabled(check_id, spec.group, spec.default_enabled, ctx.rules):
            continue
        try:
            results.append(spec.fn(ctx))
        except Exception as exc:  # noqa: BLE001  单条检查出错不能影响其余
            results.append(
                CheckResult(check_id, spec.category, "unknown", 0.0,
                            {"error": f"{type(exc).__name__}: {exc}"[:120]})
            )

    min_conf = float(ctx.rules.get("report_min_confidence", 0.6))

    fails = [r for r in results if r.verdict == "fail"]
    suspects = [
        r for r in results
        if r.verdict == "suspected" and r.confidence >= min_conf
    ]

    if fails:
        verdict = "fail"
        confidence = max(r.confidence for r in fails)
        hits = fails + suspects
    elif suspects:
        verdict = "suspected"
        confidence = max(r.confidence for r in suspects)
        hits = suspects
    else:
        verdict = "pass"
        confidence = 1.0
        hits = []

    meta = {
        "platform": ctx.platform,
        "model": ctx.model,
        "route": ctx.route,
        "persona": ctx.persona,
        "req_len": len(ctx.request_text),
        "resp_len": len(ctx.response_text),
        "finish_reason": ctx.finish_reason,
        "latency_ms": round(ctx.latency_ms, 1) if ctx.latency_ms is not None else None,
        "completion_tokens": ctx.completion_tokens,
    }

    features = _features.extract(ctx)

    return Observation.build(verdict, confidence, hits, results, meta, features)
