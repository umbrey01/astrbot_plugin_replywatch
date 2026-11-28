"""聚合与归因：把观测记录折成一张"哪里有问题"的表。

设计原则：
1. 只报"问题率"，不报绝对数 —— 不同渠道流量差异巨大
2. 样本不足时明确标注 —— 十几个样本的比例没有意义
3. 纯函数：输入记录列表，输出字典，不做 IO
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any, Iterable

PROBLEM_VERDICTS = ("suspected", "fail")

DEFAULT_MIN_SAMPLE = 30


def aggregate(
    records: Iterable[dict[str, Any]],
    group_by: str = "route",
    min_sample: int = DEFAULT_MIN_SAMPLE,
) -> dict[str, Any]:
    """按某一维度聚合。

    group_by 可取值：route / model / platform / persona
    """
    recs = list(records)
    total = len(recs)

    problems = [r for r in recs if r.get("verdict") in PROBLEM_VERDICTS]
    confirmed = [r for r in recs if r.get("verdict") == "fail"]

    # —— 分组统计 ——
    buckets: dict[str, dict[str, int]] = defaultdict(
        lambda: {"n": 0, "problems": 0, "confirmed": 0}
    )
    for r in recs:
        key = str(r.get(group_by) or "unknown")
        b = buckets[key]
        b["n"] += 1
        if r.get("verdict") in PROBLEM_VERDICTS:
            b["problems"] += 1
        if r.get("verdict") == "fail":
            b["confirmed"] += 1

    by_group: list[dict[str, Any]] = []
    for key, b in sorted(buckets.items(), key=lambda kv: -kv[1]["n"]):
        rate = b["problems"] / b["n"] if b["n"] else 0.0
        by_group.append({
            "key": key,
            "n": b["n"],
            "problems": b["problems"],
            "confirmed": b["confirmed"],
            "rate": rate,
            "sample_ok": b["n"] >= min_sample,
        })

    # —— 问题类型排行 ——
    by_category: Counter[str] = Counter()
    by_check: Counter[str] = Counter()
    for r in problems:
        for h in r.get("hits") or []:
            by_category[str(h.get("category", "?"))] += 1
            by_check[str(h.get("check", "?"))] += 1

    return {
        "total": total,
        "problems": len(problems),
        "confirmed": len(confirmed),
        "rate": (len(problems) / total) if total else 0.0,
        "group_by": group_by,
        "by_group": by_group,
        "by_category": by_category.most_common(8),
        "by_check": by_check.most_common(8),
        "min_sample": min_sample,
    }
