"""AstrBot 适配层。

职责极小：取数据 → 调 replycheck → 落盘 / 查询。
所有判定与修复逻辑都在 replycheck/ 里，本文件不含任何业务规则。

设计要点：
1. 观察器零输出：不 yield、不 return、不改 event
2. 任何异常都在本地吞掉并记 debug 日志，绝不影响消息流
3. 若当前 AstrBot 版本没有响应钩子，插件仍能加载（只保留查询指令），
   并在启动日志里明确提示——不会静默失效
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star

# 让同目录的 replycheck 可被导入
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from replycheck import (  # noqa: E402
    EvalContext,
    evaluate,
    merge_rules,
    repair_and_verify,
)
from replycheck.report import render_summary  # noqa: E402
from replycheck.stats import aggregate  # noqa: E402

# 配置里的布尔开关 → replycheck 的 check_id
REPAIR_SWITCHES: dict[str, str] = {
    "repair_zero_width": "zero_width",
    "repair_cq_code": "cq_code",
    "repair_html_entity": "html_entity_residue",
    "repair_escape": "escape_residue",
    "repair_punct_flood": "punct_flood",
    "repair_thought": "thought_leak",
    "repair_role_marker": "role_marker_leak",
    "repair_emoji": "emoji_bound",
    "repair_kaomoji": "kaomoji_forbidden",
    "repair_code_fence": "code_fence_unclosed",
}

# 当前版本是否提供"模型响应后"的钩子
HOOK_OK = hasattr(filter, "on_llm_response")


# ══════════════════════════════════════════════════════
# 配置 → 规则
# ══════════════════════════════════════════════════════

def _int_or(cfg, key: str, default: int) -> int:
    try:
        return int(cfg.get(key, default))
    except (TypeError, ValueError):
        return default


def rules_from_config(cfg) -> dict:
    """把面板配置翻译成 replycheck 的规则字典。"""
    getter = cfg.get if hasattr(cfg, "get") else (lambda k, d=None: d)

    user: dict = {
        "min_chars": _int_or(cfg, "min_chars", 8),
        "max_chars": _int_or(cfg, "max_chars", 8000),
        "max_message_chars": _int_or(cfg, "max_message_chars", 4500),
        "html_whitelist": list(getter("html_whitelist", []) or []),
        "enabled_groups": list(getter("enabled_groups", []) or []),
        "forbid_latex": bool(getter("forbid_latex", False)),
        "forbid_kaomoji": bool(getter("forbid_kaomoji", False)),
    }

    try:
        user["report_min_confidence"] = float(getter("report_min_confidence", 0.6))
    except (TypeError, ValueError):
        user["report_min_confidence"] = 0.6

    # -1 表示"不限制"，对应 core 里的 None
    for key in ("max_emoji", "min_emoji"):
        v = getter(key, -1)
        try:
            user[key] = None if int(v) < 0 else int(v)
        except (TypeError, ValueError):
            user[key] = None

    # 每个修复功能独立开关
    user["repair"] = {
        check_id: True
        for cfg_key, check_id in REPAIR_SWITCHES.items()
        if getter(cfg_key, False)
    }

    return merge_rules(user)


# ══════════════════════════════════════════════════════
# 响应 / 事件取数（全部做了防御）
# ══════════════════════════════════════════════════════

def _resp_text(resp) -> str:
    for attr in ("completion_text", "text", "content"):
        v = getattr(resp, attr, None)
        if isinstance(v, str) and v.strip():
            return v
    return ""


def _finish_reason(resp) -> str | None:
    v = getattr(resp, "finish_reason", None)
    if isinstance(v, str) and v:
        return v
    raw = getattr(resp, "raw_completion", None)
    try:
        return raw.choices[0].finish_reason
    except Exception:  # noqa: BLE001
        return None


def _completion_tokens(resp) -> int | None:
    usage = getattr(resp, "usage", None)
    if usage is None:
        usage = getattr(getattr(resp, "raw_completion", None), "usage", None)
    if usage is None:
        return None
    v = getattr(usage, "completion_tokens", None)
    if v is None and isinstance(usage, dict):
        v = usage.get("completion_tokens")
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _event_text(event) -> str:
    v = getattr(event, "message_str", "")
    return v if isinstance(v, str) else ""


def _platform(event) -> str:
    try:
        return str(event.get_platform_name() or "unknown")
    except Exception:  # noqa: BLE001
        return "unknown"


def _write_back(resp, text: str) -> bool:
    """把修复后的文本写回响应对象。失败说明当前版本不允许改写。"""
    try:
        resp.completion_text = text
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[replywatch] 无法写回修复结果（{type(exc).__name__}），本次仅记录")
        return False


def _resolve_data_dir() -> Path:
    """优先用框架的数据目录（data/plugin_data/<插件名>）；取不到才落在插件目录下的 data/。

    显式传 plugin_name 是必要的：get_data_dir() 未传时会从调用栈推断插件名，
    在包内导入时能推断出来，但被独立导入时会失败并退回插件目录。
    """
    name = _HERE.name
    for mod_path in ("astrbot.api.star", "astrbot.core.star.star_tools"):
        try:
            mod = __import__(mod_path, fromlist=["StarTools"])
            tools = getattr(mod, "StarTools", None)
            if tools is None:
                continue
            try:
                d = tools.get_data_dir(plugin_name=name)
            except TypeError:
                d = tools.get_data_dir()
            if d:
                return Path(d)
        except Exception:  # noqa: BLE001
            continue
    return _HERE / "data"


# ══════════════════════════════════════════════════════
# 插件
# ══════════════════════════════════════════════════════

class ReplyWatchPlugin(Star):
    def __init__(self, context: Context, config=None):
        super().__init__(context)
        self.config = config or {}
        self.rules = rules_from_config(self.config)
        self.enabled = bool(self.config.get("enable_observe", True))
        self.inline = bool(self.config.get("apply_repair_inline", False))
        # 是否在记录中保留原文片段（关闭后只留长度与检查项名称）
        self.store_evidence = bool(self.config.get("privacy_store_evidence", True))

        self.data_dir = _resolve_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.jsonl = self.data_dir / "events.jsonl"

        logger.info(f"[replywatch] 数据目录：{self.data_dir}")
        if HOOK_OK:
            logger.info("[replywatch] 观测已启用，仅记录，不改动消息")
        else:
            logger.warning(
                "[replywatch] 当前 AstrBot 未提供 on_llm_response 钩子，"
                "观测不可用；仅保留查询指令。请升级 AstrBot 或告知插件作者适配。"
            )

    # ── 观察器：零输出 ──
    if HOOK_OK:
        @filter.on_llm_response()
        async def on_llm_response(self, event, resp):
            try:
                await self._observe(event, resp)
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"[replywatch] 观测失败（已忽略）: {type(exc).__name__}: {exc}")

    async def _observe(self, event, resp) -> None:
        if not self.enabled:
            return
        text = _resp_text(resp)
        if not text:
            return

        route = await self._provider_id(event)
        ctx = EvalContext(
            request_text=_event_text(event),
            response_text=text,
            finish_reason=_finish_reason(resp),
            completion_tokens=_completion_tokens(resp),
            platform=_platform(event),
            model=route,
            route=route,
            rules=self.rules,
        )

        obs = evaluate(ctx)
        outcome = repair_and_verify(ctx, obs) if self.rules.get("repair") else None

        self._append(obs, outcome)

        if outcome is not None and outcome.changed and self.inline:
            _write_back(resp, outcome.text)

    async def _provider_id(self, event) -> str:
        try:
            umo = getattr(event, "unified_msg_origin", None)
            if umo is None:
                return "unknown"
            pid = await self.context.get_current_chat_provider_id(umo=umo)
            return str(pid or "unknown")
        except Exception:  # noqa: BLE001
            return "unknown"

    def _append(self, obs, outcome) -> None:
        try:
            rec = obs.to_record(include_evidence=self.store_evidence)
            if outcome is not None:
                rec["repair"] = {
                    "actions": outcome.actions,
                    "applied": outcome.applied,
                    "skipped": outcome.skipped,
                    "regression": outcome.regression,
                    "why": outcome.why,
                    "applied_inline": bool(outcome.changed and self.inline),
                }
            with self.jsonl.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[replywatch] 写盘失败，已忽略：{type(exc).__name__}: {exc}")

    # ── 查询指令 ──
    @filter.command("rw", alias={"replywatch"})
    async def rw(self, event: AstrMessageEvent):
        args = (getattr(event, "message_str", "") or "").split()
        sub = args[1].lower() if len(args) > 1 else ""
        try:
            text = self._render(sub)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[replywatch] 查询失败: {type(exc).__name__}: {exc}")
            text = "查询失败，详见 AstrBot 日志"
        yield event.plain_result(text)

    def _render(self, sub: str) -> str:
        if sub in ("path", "file", "dir"):
            return f"数据目录\n{self.data_dir}\n\n记录文件 {self.jsonl.name}"

        if sub in ("top", "排行"):
            agg = aggregate(self._load_records(None), group_by="route")
            if not agg["by_check"]:
                return "暂无问题记录"
            lines = ["高频问题（全部记录）"]
            for name, n in agg["by_check"][:10]:
                lines.append(f" {name:<24} {n}")
            return "\n".join(lines)

        days: int | None = 1
        if sub in ("7d", "week"):
            days = 7
        elif sub in ("30d", "month"):
            days = 30
        elif sub in ("all", "全部"):
            days = None
        elif sub in ("help", "?", "", "today"):
            days = 1 if sub in ("", "today") else None
            if sub in ("help", "?"):
                return (
                    "/rw       查看今日统计\n"
                    "/rw 7d    查看近七日统计\n"
                    "/rw 30d   查看近三十日统计\n"
                    "/rw all   查看全部统计\n"
                    "/rw top   查看问题类型排行\n"
                    "/rw path  查看数据目录"
                )

        recs = self._load_records(days)
        if not recs:
            return "暂无记录。请确认「启用观测」已开启，且已产生对话。"

        agg = aggregate(recs, group_by="route")
        title = "回复观测 · " + ("全部" if days is None else f"近 {days} 天")
        text = render_summary(agg, title=title, prefix="📊 ")
        return text + "\n\n发送 /rw path 可查看原始记录"

    def _load_records(self, days: int | None) -> list[dict]:
        if not self.jsonl.exists():
            return []
        today = datetime.now().date()
        out: list[dict] = []
        try:
            content = self.jsonl.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []

        for line in content.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if days is not None:
                try:
                    d = datetime.fromisoformat(str(rec.get("ts", ""))).date()
                except ValueError:
                    continue
                if (today - d).days >= days:
                    continue
            out.append(rec)
        return out
