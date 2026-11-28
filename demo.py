"""不依赖 AstrBot 的演示脚本。

用途：验证核心逻辑、观察输出形态、在你的机器上快速试规则。
运行：python demo.py

它构造 9 条代表性样本（覆盖各检查类别），跑一遍 evaluate，
再聚合出"按渠道的问题率"，打印成聊天窗口那种纯文本。
"""

from __future__ import annotations

import sys

# 终端可能是 GBK，先把标准输出切成 UTF-8，避免中文/符号触发 UnicodeEncodeError
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
except Exception:  # noqa: BLE001
    pass

from replycheck import EvalContext, evaluate, merge_rules, repair_and_verify  # noqa: E402
from replycheck.report import render_summary  # noqa: E402
from replycheck.stats import aggregate  # noqa: E402

CLEAN = "好的，我已经把这三个文件整理到「图片」目录下了。你需要我再按日期分组吗？"

SAMPLES: list[EvalContext] = [
    # 1. 正常回复
    EvalContext(
        request_text="帮我整理这几张图",
        response_text=CLEAN,
        finish_reason="stop",
        completion_tokens=42,
        latency_ms=1200,
        route="direct", model="deepseek-chat", platform="aiocqhttp",
    ),
    # 2. 提供商报告长度截断（最可靠信号）
    EvalContext(
        request_text="介绍一下这个项目",
        response_text="这个项目主要分为三个部分，第一是采集层，负责",
        finish_reason="length",
        completion_tokens=4000,
        latency_ms=9000,
        route="proxy", model="gemini-proxy", platform="aiocqhttp",
    ),
    # 3. 代码块未闭合
    EvalContext(
        request_text="写个快速排序",
        response_text="可以这样写：\n```python\ndef qsort(arr):\n    if len(arr) <= 1:\n        return arr",
        finish_reason="stop",
        latency_ms=2100,
        route="direct", model="deepseek-chat",
    ),
    # 4. 出现 HTML 标签（预设里的样式残留）
    EvalContext(
        request_text="继续",
        response_text="<div class='msg'><span>好的，我继续说明</span></div>",
        finish_reason="stop",
        latency_ms=1500,
        route="proxy", model="gemini-proxy",
    ),
    # 5. 模板占位符未替换
    EvalContext(
        request_text="生成一段欢迎语",
        response_text="欢迎你，{{user_name}}！这里是{{channel}}频道。",
        finish_reason="stop",
        latency_ms=1100,
        route="direct", model="deepseek-chat",
    ),
    # 6. 疑似拒答
    EvalContext(
        request_text="帮我写个脚本",
        response_text="抱歉，我无法提供这类内容。",
        finish_reason="stop",
        latency_ms=800,
        route="direct", model="deepseek-chat",
    ),
    # 7. 复读（文本需超过 200 字符，repeat_loop 才有判定）
    EvalContext(
        request_text="说点什么",
        response_text="\n".join(["重要的事情说三遍，我已经说过了，现在再说一遍。"] * 10),
        finish_reason="stop",
        latency_ms=3000,
        route="proxy", model="gemini-proxy",
    ),
    # 8. 空回复
    EvalContext(
        request_text="在吗",
        response_text="",
        finish_reason="stop",
        latency_ms=400,
        route="proxy", model="gemini-proxy",
    ),
    # 9. 结尾悬空（逗号结尾）
    EvalContext(
        request_text="解释一下原理",
        response_text="这个原理其实很简单，主要包括以下几个要点，",
        finish_reason="stop",
        latency_ms=2600,
        route="direct", model="deepseek-chat",
    ),
]


def main() -> None:
    rules = merge_rules({})
    print("=" * 60)
    print("逐条判定")
    print("=" * 60)

    records = []
    for i, ctx in enumerate(SAMPLES, 1):
        ctx.rules = rules
        obs = evaluate(ctx)
        records.append(obs.to_record())
        print(f"{i}. {obs.render_line()}")

    print()
    print("=" * 60)
    print("聚合（按渠道）")
    print("=" * 60)
    agg = aggregate(records, group_by="route")
    print(render_summary(agg, title="回复观测 · demo", prefix="📊 "))

    print()
    print("=" * 60)
    print("问题类型排行")
    print("=" * 60)
    for name, n in agg["by_check"]:
        print(f"  {name:<22} {n}")

    print()
    print("=" * 60)
    print("修复预览（repair 全开，leak 组启用）")
    print("=" * 60)
    repair_rules = merge_rules({"enabled_groups": ["leak"], "repair": {"*": True}})
    for i, sample in enumerate(SAMPLES, 1):
        sample.rules = repair_rules
        obs = evaluate(sample)
        out = repair_and_verify(sample, obs)
        if out.regression:
            print(f"{i}. 放弃修复：{out.why}")
        elif out.actions:
            print(f"{i}. {' / '.join(out.actions)}   （{len(out.original)} → {len(out.text)} 字）")
        elif out.skipped:
            print(f"{i}. 不可修复：{', '.join(out.skipped)}")
        else:
            print(f"{i}. 无需修复")


if __name__ == "__main__":
    main()
