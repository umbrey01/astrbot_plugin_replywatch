"""replycheck —— LLM 回复合格性判定核心。

设计约束（重要）：
1. 零框架依赖：不 import astrbot、不 import 任何第三方库
2. 纯函数：检查项不做 IO，可脱离宿主单测
3. 检查项彼此平等：通过注册表组织，不设"主检查项"
4. 永不抛异常：单个检查项内部错误降级为 unknown，不影响其余检查
"""

from .model import CheckResult, EvalContext, Observation
from . import features  # noqa: F401  触发特征注册
from . import checks  # noqa: F401  触发检查项注册
from .evaluate import evaluate
from .repair import REPAIRERS, RepairOutcome, apply_repairs, repair_and_verify
from .rules import DEFAULT_RULES, merge_rules

__all__ = [
    "CheckResult",
    "EvalContext",
    "Observation",
    "evaluate",
    "DEFAULT_RULES",
    "merge_rules",
    "REPAIRERS",
    "RepairOutcome",
    "apply_repairs",
    "repair_and_verify",
]
