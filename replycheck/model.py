"""数据结构定义。

三层职责：
    EvalContext   —— 输入：一次交互的客观事实（不含判断）
    CheckResult   —— 中间：单个检查项的结论
    Observation   —— 输出：合并后的观测记录，可序列化为 JSONL
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

Verdict = Literal["pass", "suspected", "fail", "unknown"]

# 判定强度排序：用于合并多条检查结果
_STRENGTH = {"unknown": 0, "pass": 1, "suspected": 2, "fail": 3}


@dataclass(frozen=True)
class CheckResult:
    """单个检查项的结论。

    verdict    : 结论。unknown 表示"该检查项不适用/信息不足"
    confidence : 置信度 0~1。unknown 时为 0
    evidence   : 命中的原始依据，用于人工复核
    """

    check_id: str
    category: str
    verdict: Verdict
    confidence: float
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass
class EvalContext:
    """一次交互的客观事实。检查项只读不改。"""

    request_text: str
    response_text: str

    # —— 元信息：可能为 None（中转/逆向代理常见） ——
    finish_reason: str | None = None
    completion_tokens: int | None = None
    prompt_tokens: int | None = None
    latency_ms: float | None = None

    # —— 归因维度 ——
    platform: str = "unknown"
    model: str = "unknown"
    route: str = "unknown"      # 直连 / 中转 / 逆向代理
    persona: str = "unknown"

    # —— 历史基线（由 stats 计算后回填，用于 L2 类检查） ——
    baseline: dict[str, float] = field(default_factory=dict)

    # —— 本次生效的规则 ——
    rules: dict[str, Any] = field(default_factory=dict)


@dataclass
class Observation:
    """合并后的观测记录。

    results  : 全部检查项结论（含 pass / unknown）
    hits     : 构成"问题"的结论（fail + 达到置信阈值的 suspected）
    features : 特征观测结果，仅记录，不参与判定
    """

    verdict: Verdict
    confidence: float
    hits: list[CheckResult]
    results: list[CheckResult]
    meta: dict[str, Any]
    ts: str
    features: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def build(
        cls,
        verdict: Verdict,
        confidence: float,
        hits: list[CheckResult],
        results: list[CheckResult],
        meta: dict[str, Any],
        features: dict[str, Any] | None = None,
    ) -> "Observation":
        return cls(
            verdict=verdict,
            confidence=confidence,
            hits=hits,
            results=results,
            meta=meta,
            ts=datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            features=features or {},
        )

    @property
    def is_problem(self) -> bool:
        return self.verdict in ("suspected", "fail")

    def to_record(self) -> dict[str, Any]:
        """序列化为一行 JSONL。字段带 schema 版本号，便于将来迁移。"""
        return {
            "v": 1,
            "ts": self.ts,
            **self.meta,
            "verdict": self.verdict,
            "confidence": round(self.confidence, 3),
            "hits": [
                {
                    "check": h.check_id,
                    "category": h.category,
                    "verdict": h.verdict,
                    "confidence": round(h.confidence, 3),
                    "evidence": h.evidence,
                }
                for h in self.hits
            ],
            "features": self.features,
        }

    def render_line(self) -> str:
        """单条可读摘要，供 demo 与调试使用。"""
        if not self.hits:
            return f"[{self.ts}] {self.verdict:<10} (无命中)"
        names = ", ".join(f"{h.category}:{h.check_id}" for h in self.hits)
        return f"[{self.ts}] {self.verdict:<10} conf={self.confidence:.2f}  {names}"
