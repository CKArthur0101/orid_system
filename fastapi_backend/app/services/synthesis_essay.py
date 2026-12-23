"""Whole-essay checks for integrated writing.

A new synthesis badge, and a completed essay, depend on the draft in front of
us. Earlier badges stay. A draft that dropped the story, feeling, or insight
and kept only the missing piece cannot earn a new badge.
"""
from __future__ import annotations

import re
from typing import Any

from app.content.synthesis_rubric import SYNTHESIS_CRITERIA_ORDER
from app.services.action_pass import action_level3_gap

_FEELING = (
    "覺得",
    "感到",
    "感覺",
    "開心",
    "難過",
    "生氣",
    "失望",
    "害怕",
    "感動",
    "羨慕",
    "驚訝",
    "可惜",
    "後悔",
    "心疼",
    "不開心",
)
_INSIGHT = (
    "學到",
    "明白",
    "提醒",
    "體會",
    "知道",
    "想到",
    "道理",
    "不該",
    "不要只",
    "應該",
    "學會",
)
# 「發現」單獨出現常是故事情節，例如「卻發現沒人招呼」。
# 學生寫自己的體會時，比較常說「我發現」「才發現」。
_INSIGHT_PHRASES = ("我發現", "才發現", "讓我發現")
_STORY_FRAME = ("故事", "一開始", "後來", "有一天", "書裡", "書中")
# Students often retell 朱家故事 with everyday family words instead of the book names.
_STORY_ALIASES_BY_TITLE = {
    "朱家故事": ("媽媽", "母親", "我媽", "爸爸", "父親", "我爸"),
}
_NUMBERED = re.compile(r"[①②③④]|[1-4][\.、．]")

KEEP_ESSAY_REPLY = (
    "你已經做到：\n你有把現在想到的寫出來。\n\n"
    "再想一想：\n現在這篇還不完整，故事裡發生的事、你的感受或學到的事比較少看到。\n\n"
    "可以這樣修改：\n前面寫過的故事、感受和體會請留著，再把缺少的部分補回文章裡。"
)


def _character_names(book_pack: dict[str, Any] | None) -> tuple[str, ...]:
    names: list[str] = []
    for item in (book_pack or {}).get("characters") or []:
        if isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            if name:
                names.append(name)
    title = str((book_pack or {}).get("book_title") or "").strip()
    names.extend(_STORY_ALIASES_BY_TITLE.get(title, ()))
    return tuple(names)


def essay_parts(text: str, book_pack: dict[str, Any] | None = None) -> dict[str, bool]:
    raw = (text or "").strip()
    names = _character_names(book_pack)
    story = any(name in raw for name in names) or any(cue in raw for cue in _STORY_FRAME)
    feeling = any(cue in raw for cue in _FEELING)
    insight = any(cue in raw for cue in _INSIGHT) or any(
        phrase in raw for phrase in _INSIGHT_PHRASES
    )
    action = action_level3_gap(raw, book_pack) is None
    return {
        "story": story,
        "feeling": feeling,
        "insight": insight,
        "action": action,
    }


def essay_support_present(text: str, book_pack: dict[str, Any] | None = None) -> bool:
    """The draft still reads as an essay: a story event, plus a feeling or an insight."""
    parts = essay_parts(text, book_pack)
    return bool(parts["story"] and (parts["feeling"] or parts["insight"]))


def numbered_blocks_pasted(text: str) -> bool:
    marks = set(_NUMBERED.findall(text or ""))
    return len(marks) >= 3


def cap_synthesis_levels_for_essay(
    levels: dict[str, int] | None,
    text: str,
    book_pack: dict[str, Any] | None = None,
) -> dict[str, int]:
    """Lower a level the current essay cannot support. Does not raise a level."""
    out = {key: int((levels or {}).get(key) or 0) for key in SYNTHESIS_CRITERIA_ORDER}
    if not any(out.values()) and not (text or "").strip():
        return dict(levels or {})
    parts = essay_parts(text, book_pack)
    if not parts["story"]:
        out["content_integration"] = min(out["content_integration"] or 2, 2)
        out["coherence"] = min(out["coherence"] or 2, 2)
    if not parts["feeling"] and not parts["insight"]:
        out["reflection_depth"] = min(out["reflection_depth"] or 2, 2)
    if not parts["action"]:
        out["action_application"] = min(out["action_application"] or 2, 2)
    if not (parts["story"] and parts["feeling"] and parts["insight"] and parts["action"]):
        out["content_integration"] = min(out["content_integration"] or 2, 2)
    if numbered_blocks_pasted(text) or not essay_support_present(text, book_pack):
        out["coherence"] = min(out["coherence"] or 2, 2)
    if not levels:
        return {key: out[key] for key in SYNTHESIS_CRITERIA_ORDER if out[key]}
    return {key: out[key] for key in SYNTHESIS_CRITERIA_ORDER if key in levels or out[key]}


def essay_lost_support(previous: str, current: str, book_pack: dict[str, Any] | None = None) -> bool:
    """Previous draft still had the essay body; the current draft does not."""
    if not (previous or "").strip() or not (current or "").strip():
        return False
    return essay_support_present(previous, book_pack) and not essay_support_present(current, book_pack)


def withhold_new_synthesis_badges(
    current_text: str,
    previous_text: str = "",
    book_pack: dict[str, Any] | None = None,
) -> bool:
    """True when this draft must not earn a badge it did not already have."""
    if not essay_support_present(current_text, book_pack):
        return True
    return essay_lost_support(previous_text, current_text, book_pack)


def previous_synthesis_student_text(messages: list[Any], current: str) -> str:
    """Last earlier student draft in this synthesis chat, if it differs."""
    current_norm = (current or "").strip()
    found = ""
    for message in messages or []:
        sender = str(getattr(message, "sender", "") or "")
        stage = str(getattr(message, "stage", "") or "").strip().upper()
        if sender != "student" or stage not in {"ALL", "SYNTHESIS"}:
            continue
        text = str(getattr(message, "text", "") or "").strip()
        if text and text != current_norm:
            found = text
    return found
