"""Shared level-3 action gate for both conditions.

The checks come from the D1 level-3 line: a situation or person, and one
doable step. Story-theme alignment is soft guidance only and does not block
a pass. They do not require a particular sentence pattern.
"""
from __future__ import annotations

import re
from typing import Any

_VAGUE = (
    "多一點",
    "多一些",
    "更努力",
    "要努力",
    "努力",
    "更主動",
    "主動一點",
    "幫助別人",
    "幫別人",
    "變更好",
    "更好的人",
    "變成更好",
    "要善良",
    "更用心",
    "用心一點",
)
# Keep common classroom action verbs; missing verbs caused false no_action loops.
_CONCRETE = (
    "問",
    "借",
    "說",
    "拿",
    "寫",
    "整理",
    "收",
    "洗",
    "擦",
    "講",
    "告訴",
    "聽",
    "讀",
    "鋪",
    "燙",
    "煮",
    "掃",
    "倒",
    "端",
    "切",
    "撿",
    "摺",
    "折",
    "掛",
    "種",
    "撒",
    "晾",
    "分給",
    "分享",
    "教",
    "走",
    "陪",
    "幫",
    "送",
    "給",
    "練",
    "道歉",
    "提醒",
)
_DO_WITH = ("家事", "碗", "床", "衣服", "飯", "桌子", "房間", "地板", "盤子", "題", "數學")
_SITUATION = (
    "下次",
    "以後",
    "的時候",
    "時候",
    "時",
    "早上",
    "晚上",
    "中午",
    "放學",
    "回家",
    "吃飯",
    "每天",
    "家人",
    "媽媽",
    "爸爸",
    "同學",
    "朋友",
    "弟弟",
    "妹妹",
    "老師",
    "爺爺",
    "奶奶",
    "阿公",
    "阿嬤",
    "哥哥",
    "姊姊",
    "姐姐",
    "有人",
    "別人",
    "他",
    "她",
)

_CONTROL_GAP = {
    "no_action": "還沒寫出你要做的那一步。",
    "vague": "這比較像心願。請寫出你要做的那一步。",
    "situation": "再寫出這個動作是在什麼時候，或是對誰做。",
}

_ACTION_START = re.compile(r"(我會|我要|我打算|我可以|我想)")
_SENTENCE_END = re.compile(r"[。！？\n]")
_GAP_SENTENCE_SPLIT = re.compile(r"[。！？；\n]")
# Explicit "doable step" phrasing that stands in for 我 (kept narrow on purpose:
# bare 會／應該／就會 would let principles and pasted story text pass).
_ACTION_MODAL = re.compile(
    r"(就可以|可以先|可以在|可以幫|可以去|可以把|可以做|會先|要先)"
)
# Soft UI cap only; never hard-cut mid-thought when no punctuation boundary exists.
_SOFT_QUOTE_MAX = 160


def action_scope_markers(book_pack: dict[str, Any] | None) -> tuple[str, ...]:
    """Book theme markers kept for soft prompt context only (not a pass gate)."""
    raw = (book_pack or {}).get("d_action_markers") or []
    return tuple(str(item).strip() for item in raw if str(item).strip())


def _clause_from(raw: str, start: int) -> str:
    """Take from start through the end of that sentence, or the rest of the draft."""
    rest = raw[start:]
    end = _SENTENCE_END.search(rest)
    if end and end.start() > 0:
        return rest[: end.start()].strip()
    return rest.strip()


def _self_clause(text: str) -> str:
    """Full action clause from the last 我會／我要… (or last 我) to sentence end.

    Judgment and quotes both use this full clause — no fixed 48/60-char window.
    """
    raw = text or ""
    matches = list(_ACTION_START.finditer(raw))
    if matches:
        return _clause_from(raw, matches[-1].start())
    idx = raw.rfind("我")
    if idx < 0:
        return raw
    return _clause_from(raw, idx)


def _quote_for_gap(text: str) -> str:
    """Quote the full action clause; soft-truncate only at punctuation if extreme."""
    clause = _self_clause(text).strip().rstrip("。！？\n\r")
    if not clause:
        clause = (text or "").strip().rstrip("。！？\n\r")
    if len(clause) <= _SOFT_QUOTE_MAX:
        return clause
    window = clause[:_SOFT_QUOTE_MAX]
    for mark in ("，", "。", "！", "？", "、", "；", " ", "\n"):
        cut = window.rfind(mark)
        if cut >= 24:
            return clause[:cut]
    # Prefer the full clause over a mid-thought hard cut.
    return clause


def action_level3_gap(text: str, book_pack: dict[str, Any] | None = None) -> str | None:
    """Return the first missing level-3 piece, or None when the action passes.

    Codes: no_action, vague, situation.
    book_pack is accepted for call-site compatibility; theme markers are not gated.
    """
    del book_pack
    raw = (text or "").strip()
    if not raw:
        return "no_action"
    # Judge every sentence, not only the last one: one weak closing line (e.g. a
    # filled-in "我可以做的一件小事是…") must not hide a valid action before it.
    saw_wish = False
    for sentence in _GAP_SENTENCE_SPLIT.split(raw):
        sentence = sentence.strip()
        if not sentence:
            continue
        # "我" is not required when the sentence itself states a doable step
        # ("一回家寫完功課就可以先幫忙收桌子"). 先生 must not count as 先.
        if "我" not in sentence and not _ACTION_MODAL.search(sentence.replace("先生", "")):
            continue
        clause = _self_clause(sentence) if "我" in sentence else sentence
        cleaned = clause
        for word in _VAGUE:
            cleaned = cleaned.replace(word, "")
        concrete = any(word in cleaned for word in _CONCRETE) or (
            "做" in cleaned and any(word in cleaned for word in _DO_WITH)
        )
        if concrete:
            if not any(word in raw for word in _SITUATION):
                return "situation"
            return None
        if any(word in clause for word in _VAGUE):
            saw_wish = True
    return "vague" if saw_wish else "no_action"


def control_action_gap_text(text: str, book_pack: dict[str, Any] | None = None) -> str | None:
    """Fixed card line. No quotation and no question."""
    gap = action_level3_gap(text, book_pack)
    if gap is None:
        return None
    return _CONTROL_GAP[gap]


def cap_synthesis_action_level(
    levels: dict[str, int] | None,
    text: str,
    book_pack: dict[str, Any] | None = None,
) -> dict[str, int]:
    """Keep a model score from treating a vague action as level 3."""
    out = dict(levels or {})
    if action_level3_gap(text, book_pack) is None:
        return out
    current = int(out.get("action_application") or 2)
    out["action_application"] = min(current, 2)
    return out


def experimental_action_override(
    *,
    stage: str,
    student_text: str,
    book_pack: dict[str, Any] | None,
    ok: bool,
    missing: list[str],
    suggestions: list[str],
    rubric_meta: dict[str, Any],
    keep_model_sentences: bool,
) -> tuple[bool, list[str], list[str], dict[str, Any]]:
    """If the shared gate fails, the stage cannot pass.

    A model revision is kept. A false pass is replaced with one quoted gap
    and one question, which is the experimental card, not the fixed control card.
    """
    if (stage or "").strip().upper() != "D":
        return ok, missing, suggestions, rubric_meta
    gap = action_level3_gap(student_text, book_pack)
    if gap is None:
        return ok, missing, suggestions, rubric_meta

    out = dict(rubric_meta or {})
    levels = out.get("rubric_level_estimate")
    if isinstance(levels, dict):
        levels = dict(levels)
    else:
        levels = {}
    levels["D1"] = "2 接近"
    out["rubric_level_estimate"] = levels
    out["rubric_focus"] = "D1"
    out["action_level3_guard"] = gap

    if keep_model_sentences and missing:
        return False, missing[:1], suggestions[:1], out

    quote = _quote_for_gap(student_text)
    if gap == "situation":
        miss = f"你寫的「{quote}」還沒有寫出在什麼時候做，或是對誰做。"
        question = "這件事你會在什麼時候做，或是對誰做？"
    else:
        miss = f"你寫的「{quote}」還沒有寫出要做的那一步。"
        question = "你會先做哪一個動作？"
    return False, [miss], [question], out
