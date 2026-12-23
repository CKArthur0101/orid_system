from __future__ import annotations

from uuid import UUID, uuid4
from typing import Optional, Any, Iterable, Tuple, List, Dict, Union
from dataclasses import dataclass, field
import asyncio
import os
import re
import json
import logging
import time
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from pydantic import BaseModel, Field
from openai import AsyncOpenAI, BadRequestError

from app.database import get_async_session, User
from app.users import current_active_user
from app.models import Reading, OridSession, OridChatMessage, OridWeekSubmission, OridStageAttempt, OridFeedbackEvent, OridBadgeEvent, OridWeeklyResearchSummary
from app.schemas import (
    ReadingCreate, ReadingRead,
    OridSessionCreate, OridSessionRead,
    OridWritingCreate, OridWritingUpdate, OridWritingRead,
    OridMessageRead,
    OridMeCapabilitiesRead,
    WritingCoachChatRequest,
    WritingCoachChatResponse,
    PromptUsageRequest,
    PromptUsageResponse,
    ControlCheckRequest,
    ControlCheckResponse,
    OridProgressRead,
)

router = APIRouter(tags=["orid"])
logger = logging.getLogger(__name__)

# ----------------------------
# Prompt bank & Checker
# ----------------------------
PROMPTS_OK = True
PROMPTS_IMPORT_ERROR: Optional[str] = None
CHECKER_OK = True
CHECKER_IMPORT_ERROR: Optional[str] = None

from app.prompts.shared_parts.book_context import (
    build_book_context_block,
    build_synthesis_book_context,
)
from app.prompts.builders.writing_feedback import build_genai_feedback_prompts
from app.prompts.builders.writing_assist import build_writing_d1_prompts, build_writing_d2_prompts
from app.prompts.parsers.writing_assist import parse_writing_assist_response
from app.prompts.builders.coach_chat import (
    build_synthesis_coach_system_prompt,
    build_writing_coach_system_prompt,
)
from app.prompts.playbook_variants import pick_variant
from app.utils import strip_markdown_for_student_chat
from app.services.orid_rubric_scoring import (
    apply_single_level_estimate,
    collect_levels_from_writing_obj,
    parse_level,
    primary_orid_level_from_rubric_meta,
)
from app.services.orid_badges import (
    calculate_earned_badges,
    calculate_earned_synthesis_badges,
    encouragement_badges_from_writing,
    get_new_badges,
    get_earned_badges_from_db,
    load_session_progress,
    record_badge_events,
    stages_passed_from_orid_levels,
    stages_passed_from_writing_obj,
)
from app.content.synthesis_rubric import (
    SYNTHESIS_CRITERIA_ORDER,
    align_synthesis_reply_with_levels,
    drop_false_synthesis_mismatch_reply,
    ensure_synthesis_mismatch_reply,
    first_synthesis_gap,
    normalize_synthesis_levels,
    synthesis_visible_reply,
)
from app.services.orid_research_summary import (
    bump_guide_use,
    bump_save_and_maybe_revision,
    mark_submitted,
    sync_autosave_word_count,
    sync_badges,
)
from app.prompts.policy.student_input_bucket import (
    classify_student_input,
    skip_book_grounding_enforcement,
)
from app.prompts.policy.feedback_focus import detect_feedback_strength
from app.prompts.policy.control_feedback import (
    format_control_feedback_reply,
    format_control_free_text_reply,
)
from app.prompts.policy.genai_completed_feedback import format_genai_completed_feedback_reply
from app.content.rubrics import WEEK1_ORID_RUBRIC, WEEK1_SEL_RUBRIC, WEEK3_ORID_RUBRIC, WEEK3_SEL_RUBRIC, WEEK5_ORID_RUBRIC, WEEK5_SEL_RUBRIC
from app.prompts.policy.turn_destination import (
    CONTROL_O_META_MISSING,
    CONTROL_O_META_SUGGESTION,
    is_o_placeholder_or_stuck_draft,
    personalized_control_praise_line,
    strip_orid_stage_tag,
    student_o_meta_stuck,
)
from app.prompts.builders.checker import build_book_grounding_checker_prompts
from app.prompts.policy.grounding import (
    align_grounding_span,
    clear_synthesis_mismatch_quote_if_book_supported,
    extract_story_reference_blob,
    extract_unsupported_action_phrase,
    extract_wrong_concrete_noun,
    first_concrete_mismatch_sentence,
    book_contrast_noun_for,
    looks_likely_factual_mismatch,
    looks_likely_ungrounded_in_book,
    normalize_match_text,
    soften_overstrict_grounding_feedback,
)
from app.prompts.parsers.json_payloads import (
    extract_json_object,
    parse_book_grounding_checker_json,
)
from app.services.rag import get_feedback_rag_context
from app.services.orid_condition import (
    CONTROL_AI_FORBIDDEN_DETAIL,
    is_control_condition,
    normalize_orid_condition,
    session_condition_from_user_orid_condition,
)
from app.services.orid_writing_store import ensure_orid_writing_obj, upsert_feedback_into_stage
from app.services.control_check import silent_stage_checks, silent_synthesis_checks
from app.services.action_pass import cap_synthesis_action_level, experimental_action_override
from app.services.synthesis_essay import (
    KEEP_ESSAY_REPLY,
    cap_synthesis_levels_for_essay,
    essay_lost_support,
    essay_support_present,
    previous_synthesis_student_text,
    withhold_new_synthesis_badges,
)
from app.content.week_plan import (
    DEMO_WEEK,
    STAGE_KEYS,
    TOTAL_WEEKS,
    WEEK_PLAN,
    badge_ids_available_for_week,
    book_unit_for_week,
    content_book_unit_for_week,
    is_synthesis_week,
    is_valid_week,
    orid_source_weeks_for_synthesis,
    reference_weeks,
    task_type_for_week,
    writable_stages,
)
from app.content.week_access import (
    is_week_open_for_students,
    unlocked_formal_weeks_for_login,
)
# ----------------------------
# OpenAI settings (from env)
# ----------------------------
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-6-luna")
OPENAI_REASONING_EFFORT = (os.getenv("OPENAI_REASONING_EFFORT") or "medium").strip() or "medium"

OPENAI_MAX_COMPLETION_TOKENS = int(
    os.getenv("OPENAI_MAX_COMPLETION_TOKENS")
    or os.getenv("OPENAI_MAX_TOKENS")
    or "260"
)

OPENAI_TEMPERATURE_RAW = os.getenv("OPENAI_TEMPERATURE")
OPENAI_TEMPERATURE: Optional[float] = None
if OPENAI_TEMPERATURE_RAW:
    try:
        OPENAI_TEMPERATURE = float(OPENAI_TEMPERATURE_RAW)
    except Exception:
        OPENAI_TEMPERATURE = None

OPENAI_ENABLED = bool((OPENAI_API_KEY or "").strip())
client: Optional[AsyncOpenAI] = AsyncOpenAI(api_key=OPENAI_API_KEY) if OPENAI_ENABLED else None


def _openai_call_kwargs(
    *,
    reasoning_effort: Optional[str] = None,
    **extra: Any,
) -> Dict[str, Any]:
    """Base chat-completions kwargs: model + reasoning_effort (+ optional extras)."""
    kwargs: Dict[str, Any] = {"model": OPENAI_MODEL, **extra}
    effective_reasoning = reasoning_effort or OPENAI_REASONING_EFFORT
    if effective_reasoning:
        kwargs["reasoning_effort"] = effective_reasoning
    return kwargs


async def _chat_completion(
    messages: List[Dict[str, str]],
    *,
    max_completion_tokens: Optional[int] = None,
    temperature: Optional[float] = None,
    response_format: Optional[Dict[str, Any]] = None,
    reasoning_effort: Optional[str] = None,
) -> str:
    if client is None:
        raise HTTPException(
            status_code=503,
            detail="OPENAI_API_KEY 未設定，LLM 功能暫不可用（但登入/Docs 應可正常）。",
        )

    kwargs: Dict[str, Any] = _openai_call_kwargs(
        messages=messages,
        reasoning_effort=reasoning_effort,
    )
    if max_completion_tokens is not None:
        kwargs["max_completion_tokens"] = max_completion_tokens
    if temperature is not None:
        kwargs["temperature"] = temperature
    if response_format is not None:
        kwargs["response_format"] = response_format

    def _content(resp: Any) -> str:
        try:
            return (resp.choices[0].message.content or "").strip()
        except Exception:
            return ""

    try:
        resp = await client.chat.completions.create(**kwargs)
        return _content(resp)
    except BadRequestError as e:
        msg = str(e)
        if "temperature" in msg and ("unsupported" in msg or "Only the default" in msg):
            kwargs.pop("temperature", None)
            resp = await client.chat.completions.create(**kwargs)
            return _content(resp)
        if "max_completion_tokens" in msg and "unsupported" in msg:
            kwargs.pop("max_completion_tokens", None)
            resp = await client.chat.completions.create(**kwargs)
            return _content(resp)
        if "response_format" in msg and "unsupported" in msg:
            kwargs.pop("response_format", None)
            resp = await client.chat.completions.create(**kwargs)
            return _content(resp)
        if "reasoning_effort" in msg and "unsupported" in msg:
            kwargs.pop("reasoning_effort", None)
            resp = await client.chat.completions.create(**kwargs)
            return _content(resp)
        raise


# ----------------------------
# ORID runtime knobs
# ----------------------------
def _env_bool(name: str, default: bool = False) -> bool:
    v = (os.getenv(name) or "").strip().lower()
    if not v:
        return default
    return v in {"1", "true", "yes", "y", "on"}


ORID_DEMO_MODE = _env_bool("ORID_DEMO_MODE", True)
ORID_HISTORY_LIMIT = int(os.getenv("ORID_HISTORY_LIMIT", "10"))

ORID_REQUIRED_PASS_DEFAULT = int(os.getenv("ORID_REQUIRED_PASS", "2"))
ORID_REQUIRED_PASS_O = int(os.getenv("ORID_REQUIRED_PASS_O", str(ORID_REQUIRED_PASS_DEFAULT)))
ORID_REQUIRED_PASS_R = int(os.getenv("ORID_REQUIRED_PASS_R", str(ORID_REQUIRED_PASS_DEFAULT)))
ORID_REQUIRED_PASS_I = int(os.getenv("ORID_REQUIRED_PASS_I", str(ORID_REQUIRED_PASS_DEFAULT)))
ORID_REQUIRED_PASS_D = int(os.getenv("ORID_REQUIRED_PASS_D", str(ORID_REQUIRED_PASS_DEFAULT)))

ORID_MIN_AI_TURNS_DEFAULT = int(os.getenv("ORID_MIN_AI_TURNS", "1"))
ORID_MIN_AI_TURNS_O = int(os.getenv("ORID_MIN_AI_TURNS_O", str(ORID_MIN_AI_TURNS_DEFAULT)))
ORID_MIN_AI_TURNS_R = int(os.getenv("ORID_MIN_AI_TURNS_R", str(ORID_MIN_AI_TURNS_DEFAULT)))
ORID_MIN_AI_TURNS_I = int(os.getenv("ORID_MIN_AI_TURNS_I", str(ORID_MIN_AI_TURNS_DEFAULT)))
ORID_MIN_AI_TURNS_D = int(os.getenv("ORID_MIN_AI_TURNS_D", str(ORID_MIN_AI_TURNS_DEFAULT)))
ORID_PROGRESSION_MODE = (os.getenv("ORID_PROGRESSION_MODE") or "guided").strip().lower()
ORID_GUIDED_STUCK_THRESHOLD = int(os.getenv("ORID_GUIDED_STUCK_THRESHOLD", "3"))
ORID_GUIDED_PASS_RELAX = int(os.getenv("ORID_GUIDED_PASS_RELAX", "1"))
ORID_GUIDED_MIN_PASS = int(os.getenv("ORID_GUIDED_MIN_PASS", "1"))
ORID_GUIDED_RELAX_MIN_TURNS = int(os.getenv("ORID_GUIDED_RELAX_MIN_TURNS", "0"))

ORID_FOLLOWUP_MAX_COMPLETION_TOKENS = int(os.getenv("ORID_FOLLOWUP_MAX_COMPLETION_TOKENS", "120"))
ORID_FOLLOWUP_TEMPERATURE = float(os.getenv("ORID_FOLLOWUP_TEMPERATURE", "0.7"))
ORID_FEEDBACK_MAX_COMPLETION_TOKENS = int(
    os.getenv(
        "ORID_FEEDBACK_MAX_COMPLETION_TOKENS",
        str(max(int(OPENAI_MAX_COMPLETION_TOKENS or 0), 1800)),
    )
)
ORID_FEEDBACK_RETRY_MAX_COMPLETION_TOKENS = int(
    os.getenv(
        "ORID_FEEDBACK_RETRY_MAX_COMPLETION_TOKENS",
        str(max(ORID_FEEDBACK_MAX_COMPLETION_TOKENS, 3000)),
    )
)
ORID_OFFTOPIC_STRICT = _env_bool("ORID_OFFTOPIC_STRICT", False)
ORID_FEEDBACK_INTERNAL_PLANNER = _env_bool("ORID_FEEDBACK_INTERNAL_PLANNER", False)
ORID_CHAT_PROMPT_VERSION = os.getenv("ORID_CHAT_PROMPT_VERSION", "orid-chat-v2.2")
ORID_LIMIT_PER_MINUTE = int(os.getenv("ORID_LIMIT_PER_MINUTE", "30"))
ORID_LIMIT_WINDOW_SECONDS = int(os.getenv("ORID_LIMIT_WINDOW_SECONDS", "60"))
ORID_MAIN_FALLBACK_TEMPERATURE = float(os.getenv("ORID_MAIN_FALLBACK_TEMPERATURE", "0.9"))

ORID_ALLOW_HEURISTIC_PASS = _env_bool("ORID_ALLOW_HEURISTIC_PASS", False)
ORID_ENABLE_RATE_LIMIT = _env_bool("ORID_ENABLE_RATE_LIMIT", True)


def get_required_pass(stage: str) -> int:
    s = (stage or "O").strip().upper()
    if s == "O":
        return ORID_REQUIRED_PASS_O
    if s == "R":
        return ORID_REQUIRED_PASS_R
    if s == "I":
        return ORID_REQUIRED_PASS_I
    if s == "D":
        return ORID_REQUIRED_PASS_D
    return ORID_REQUIRED_PASS_DEFAULT




def _user_role(user: User) -> str:
    return str(getattr(user, "role", "student") or "student").strip().lower()


def _reject_student_flow_for_teacher(user: User) -> None:
    if _user_role(user) == "teacher":
        raise HTTPException(status_code=403, detail="教師帳號請使用教師儀表板。")


def _is_teacher_or_admin(user: User) -> bool:
    return _user_role(user) in {"teacher", "admin"}


def _require_teacher_or_admin(user: User) -> None:
    if not _is_teacher_or_admin(user):
        raise HTTPException(status_code=403, detail="權限不足")


# ----------------------------
# ORID stage helpers
# ----------------------------
STAGE_ORDER = ["O", "R", "I", "D"]

_GENERIC_QUESTION_PATTERNS = [
    r"故事發生了什麼",
    r"說說故事",
    r"有什麼感覺",
    r"提醒我們什麼",
    r"你會怎麼做",
    r"接著是哪一件事讓情況開始改變",
    r"接著發生了什麼",
    r"哪一件事讓情況開始改變",
    r"讓情況開始改變",
    r"情況開始改變",
    r"哪一件事讓",
]

_O_ANGLE_FALLBACKS: list[str] = [
    "照時間順序，你剛剛說的那段之後，故事裡接著發生了什麼",
    "接下來是誰先做了什麼，讓後面跟著變化",
    "如果把那一幕再放大一點，你還看到故事裡哪個關鍵動作",
    "你覺得先出現的是誤會還是情緒，故事裡哪裡看得出來",
    "故事裡下一個轉折點發生在什麼場景",
]


def next_stage(stage: str) -> str:
    if stage not in STAGE_ORDER:
        return "O"
    idx = STAGE_ORDER.index(stage)
    return STAGE_ORDER[min(idx + 1, len(STAGE_ORDER) - 1)]


def _sanitize_one_question(text: str) -> str:
    t = (text or "").strip().replace("?", "？")
    if not t:
        return "你可以再說清楚一點嗎？"
    # Trim obvious stutter artifacts in generated question text.
    t = re.sub(r"\s+", " ", t)
    for m in re.finditer(r"([\u4e00-\u9fff])\1{1,}", t):
        ch = m.group(1)
        if ch not in {"哈", "呵", "啊", "嗯"}:
            t = t.replace(m.group(0), ch)
    if "？" not in t:
        return t + "？"
    first = t.split("？", 1)[0].strip()
    return first + "？"


def _looks_generic_question(text: str) -> bool:
    s = (text or "").strip()
    if not s:
        return True
    return any(re.search(p, s) for p in _GENERIC_QUESTION_PATTERNS)


_GENERIC_ANCHOR_PREFIXES = (
    "提醒", "我們", "不要", "如果", "下次", "我會", "先", "再", "因為", "所以", "可以", "覺得", "感覺", "想法", "做法",
)


_ACTION_KW = ["下次", "我會", "先", "再", "怎麼做", "做法", "行動", "問清楚", "深呼吸", "停一下", "分享", "決定"]
_INTERPRETIVE_KW = ["提醒", "道理", "學到", "我覺得", "我認為", "代表", "意思", "重要", "價值", "因為", "所以"]
_REFLECTIVE_KW = ["感覺", "感受", "難過", "失望", "開心", "生氣", "不公平", "擔心", "安心", "害怕", "同情"]






def ai_prompt_by_stage(stage: str) -> str:
    s = (stage or "O").strip().upper()
    if s == "O":
        return _sanitize_one_question("接著是哪一件事讓情況開始改變")
    if s == "R":
        return _sanitize_one_question("故事裡哪一幕最讓你有這種感覺")
    if s == "I":
        return _sanitize_one_question("故事裡哪個地方最能支持你的想法")
    return _sanitize_one_question("下次遇到類似情況，你會先做哪一個小動作")




# ----------------------------
# PASS-tag parsing
# ----------------------------
PASS_RE = re.compile(r"【PASS:(true|false)】", re.IGNORECASE)
NEXT_RE = re.compile(r"【NEXT:([ORID])】", re.IGNORECASE)
REASON_RE = re.compile(r"【REASON:(.*?)】")




# ----------------------------
# Week reading defaults
# ----------------------------
DEFAULT_READING_TITLE_TEMPLATE = "第 {week} 週（暫定教材）"

BOOK_PACK_BY_WEEK: dict[int, dict[str, Any]] = {
    1: {
        "schema": "book_pack_v1",
        "version": 4,
        "rag_source": "file",
        "embedding_bundle_id": "week_1",
        "full_text_path": "/app/shared-data/book_pack_week1.json",
        "book_title": "阿松爺爺的柿子樹",
        "grade": "國小高年級（五、六年級）",
        "core_theme": ["分享與獨占", "轉念與創意", "衝動的後果", "把好東西變成大家的好"],
        "characters": [
            {"name": "阿松爺爺", "role": "很喜歡自家甜柿子，一開始常獨占，不想分給別人"},
            {"name": "哎喲奶奶", "role": "新鄰居，總能把柿子蒂、葉子、樹枝變成有趣又有用的東西"},
            {"name": "小朋友們", "role": "跟著哎喲奶奶一起玩、一起做，也願意最後一起幫忙播種"},
        ],
        "setting": ["阿松爺爺家與隔壁哎喲奶奶家", "柿子樹旁與院子", "秋天柿子成熟時"],
        "key_events": [
            "阿松爺爺家的柿子很甜，但他一直獨占，故意在大家面前大口吃。",
            "哎喲奶奶搬來後，阿松爺爺只給她柿子蒂；她卻開心收下。",
            "哎喲奶奶和孩子們用柿子蒂玩陀螺，阿松爺爺怕被要走，急忙把柿子全藏進倉庫。",
            "後來他又把葉子打落藏起來、再把樹枝拿給大家；哎喲奶奶和孩子們照樣玩得很開心。",
            "阿松爺爺一急之下砍樹，回神只剩樹樁，難過地哭了。",
            "哎喲奶奶提醒：若留一顆柿子，裡面的子可以種。",
            "阿松爺爺拿出藏起來的柿子，大家一起吃、一起撒種子，期待長出更多甜柿子。",
        ],
        "story_excerpts": [
            "阿松爺爺家的柿子好甜，可是他一直獨占，還故意在大家面前狼吞虎嚥，讓人只能看著流口水。",
            "哎喲奶奶搬來時稱讚柿子，阿松爺爺卻只給她吃完剩下的柿子蒂。哎喲奶奶仍笑著說謝謝。",
            "隔天，哎喲奶奶和孩子們用柿子蒂打陀螺，玩得很開心。阿松爺爺怕大家來要，急忙把柿子全採下來藏進倉庫。",
            "哎喲奶奶來時，樹上已沒柿子。阿松爺爺改給枯葉，哎喲奶奶和孩子們又把葉子做成項鍊和娃娃。",
            "阿松爺爺再把葉子都打落藏起來，最後連樹枝也給了出去。孩子們用樹枝串麵糰烤麵包，院子裡更熱鬧。",
            "阿松爺爺一急又去砍樹，直到看到只剩樹樁才驚醒，抱著頭大哭：我怎麼會做出這種事。",
            "哎喲奶奶說，如果留一顆柿子，裡面的種子還能拿來種。阿松爺爺立刻拿出倉庫裡好多柿子，請大家吃完把種子到處撒下。",
            "最後大家一起吃甜柿、一起撒種，盼望長出更多柿子。阿松爺爺從獨占慢慢走向分享。",
        ],
        "orid_prompt_bank": {
            "O": [
                "故事一開始，阿松爺爺對柿子是怎麼做的？哪一句或哪個動作看得出來？",
                "阿松爺爺第一次給哎喲奶奶的是什麼？哎喲奶奶怎麼回應？",
                "拿到柿子蒂後，哎喲奶奶和小朋友做了什麼？",
                "阿松爺爺看到孩子們玩柿子蒂後，馬上做了哪件事？",
                "樹上沒有柿子之後，阿松爺爺又拿出什麼給大家？",
                "葉子那一段裡，孩子們把葉子做成了哪些東西？",
                "後來大家又用樹枝做了什麼活動？",
                "阿松爺爺為什麼會去砍樹？砍完後他看到什麼？",
                "哎喲奶奶說了哪句話，讓事情開始轉回來？",
                "最後大家一起做了哪兩件事，讓故事結尾和開頭不一樣？",
                "如果照順序說一次，你會怎麼用「先…再…最後…」整理？",
                "你覺得哪一幕是全書最大轉折？那一幕前後各發生了什麼？",
            ],
            "R": [
                "如果你是看著柿子卻吃不到的孩子，你第一個感覺會是什麼？",
                "當阿松爺爺只給柿子蒂時，你覺得哎喲奶奶心裡比較像哪種感受？",
                "你看到阿松爺爺一直把東西藏起來時，心情是緊張、生氣，還是難過？為什麼？",
                "阿松爺爺發現只剩樹樁那一刻，你覺得他最強烈的感覺是什麼？",
                "故事裡哪一幕讓你最心疼？你心疼的是誰？",
                "哪一幕讓你覺得比較溫暖？是什麼讓你有這種感覺？",
                "如果你在現場，你會先安慰阿松爺爺還是先安慰小朋友？為什麼？",
                "你覺得哎喲奶奶在每次說謝謝時，心裡可能在想什麼？",
                "如果這件事發生在班上，班上同學的情緒可能怎麼變化？",
                "你比較像故事裡哪個角色的心情路線？從哪一幕開始像？",
            ],
            "I": [
                "你覺得這個故事最想提醒我們的一件事是什麼？",
                "為什麼同樣是柿子蒂、葉子、樹枝，在哎喲奶奶手上會變成快樂？",
                "你覺得阿松爺爺真正失去的是柿子，還是別的東西？為什麼？",
                "哎喲奶奶一直說謝謝，這在故事裡有什麼力量？",
                "你怎麼理解「留一顆柿子，留下一個可能」這個想法？",
                "阿松爺爺從獨占到分享，最關鍵的轉折點是哪一幕？",
                "你覺得故事想談的是資源分配、公平，還是人與人的關係？為什麼？",
                "如果把這本書變成一句提醒語，你會寫哪一句？",
                "你認為故事在告訴我們：遇到想獨占時，應該先想哪件事？",
                "你覺得『把好東西變成大家的好』在這本書裡是怎麼被做到的？",
            ],
            "D": [
                "下次你很想把東西留給自己時，你會先做哪一個小動作讓自己停一下？",
                "如果你發現自己像阿松爺爺一樣越藏越緊張，你會先找誰說一聲？",
                "這週你要做一個分享行動的話，會分享什麼、跟誰分享？",
                "遇到誤會時，你會怎麼用一句話先問清楚，不讓衝動變大？",
                "如果班上有人被排除在外，你願意先做哪個小幫忙？",
                "你可以設一個提醒自己不衝動的口訣嗎？",
                "你打算怎麼做，才能把「我的東西」變成「大家都能一起用」？",
                "如果你今天就要練習一次，你第一步會在什麼情境做？",
                "你會用什麼方法檢查自己有沒有真的做到這個行動？",
                "如果今天沒做到，你明天會怎麼調整讓自己比較做得到？",
            ],
        },
        "writing_guide": {
            "O": "客觀：說清楚角色、事件與順序（先…再…最後…），不加評價。",
            "R": "感受：用情緒詞描述心情，並連回一個故事畫面（因為…所以…）。",
            "I": "意義：提出一個提醒/道理，並用故事中的一個轉折當理由。",
            "D": "行動：寫一個可執行的小步驟（下次我會…在…先…再…）。",
        },
        "d_action_scope": (
            "行動本身要直接用在分享或一起使用東西上，例如把東西分給別人、借給同學、和大家一起用。"
            "只有個人練習、自我進步，或和別人無關的努力，但沒有實際連到分享或一起使用，不算符合本書 D 行動主題。"
        ),
        "d_action_student_theme": "把東西和別人一起分享",
        "d_action_question": "讀完《阿松爺爺的柿子樹》，你可以和誰分享什麼？",
        "d_action_markers": ["分享", "分給", "一起", "借"],
        "writing_rubric": WEEK1_ORID_RUBRIC,
        "sel_rubric": WEEK1_SEL_RUBRIC,
    },
    # ── Book 2：《朱家故事》 ─────────────────────────────────────────────────
    3: {
        "schema": "book_pack_v1",
        "version": 2,
        "rag_source": "file",
        "embedding_bundle_id": "week_3",
        "full_text_path": "/app/shared-data/book_pack_week3.json",
        "book_title": "朱家故事",
        "grade": "國小五年級",
        "core_theme": ["家事分工", "家庭關係", "尊重與體諒", "責任感", "共同合作"],
        "d_action_scope": (
            "行動本身要直接用在家庭或共同生活中，例如分擔家事、照顧自己的物品、"
            "體諒或感謝家人、主動詢問家人是否需要幫忙、和家人合作。"
            "只有個人練習、自我進步或培養毅力，但沒有實際連到家人、家事或共同分擔，不算符合本書 D 行動主題。"
        ),
        "d_action_student_theme": "一起分擔家事、體諒家人",
        "d_action_question": "讀完《朱家故事》，你可以為家人主動做哪一件事？",
        "d_action_markers": ["家人", "家事", "洗碗", "碗", "鋪", "燙", "洗衣", "衣服", "掃", "收", "床", "煮", "飯", "感謝", "謝謝", "幫忙"],
        "characters": [
            {"name": "朱先生", "role": "父親，一開始習慣叫朱太太準備餐點與做家事，朱太太離開後才發現自己必須自己照顧自己，之後改變態度幫忙洗碗和燙衣服"},
            {"name": "朱太太", "role": "母親，平常負責清洗碗盤、鋪床、清掃、洗衣、燙衣、準備飯菜，還要出門上班；被家人催促卻不被感謝，最後留下紙條離開家，回來後看到家人願意改變才決定留下"},
            {"name": "小吉", "role": "朱先生和朱太太的兒子，一開始每天催媽媽準備早飯和晚飯，朱太太不在時才學到要自己負責，之後幫忙鋪床"},
            {"name": "小利", "role": "朱先生和朱太太的另一個兒子，和小吉一起經歷家庭改變的過程，也幫忙鋪床"},
        ],
        "setting": ["朱家的花園洋房", "餐桌與廚房", "壁爐旁", "家中各個房間", "車庫"],
        "key_events": [
            "朱先生和兩個兒子小吉、小利住在漂亮的花園洋房裡，還有一輛很漂亮的車子放在很漂亮的車庫裡，朱太太在家中忙著。",
            "每天早上，朱先生在出門上班前叫朱太太拿早飯；小吉和小利在出門上學前也催朱太太準備早飯。",
            "大家全出門後，朱太太清洗碗盤、鋪床、清掃房間，然後才出門上班。",
            "每天傍晚，孩子們放學後催朱太太準備晚飯；朱先生下班後也說餓死了要朱太太快點。",
            "一家人吃完飯，朱太太繼續洗碗、洗衣、燙衣服，再準備隔天的飯菜。",
            "有一天傍晚，孩子們放學回家，發現沒有人招呼他們；朱先生回家後找不到朱太太。",
            "朱先生在壁爐上找到一封信，打開後只有一張紙，上面寫著「你們是豬！」",
            "朱先生和孩子們不好意思自己做飯，但試了之後花很多小時，而且做得難吃極了。",
            "朱太太不在家的幾天裡，三人從不洗碗盤也從不洗衣服，家裡很快變得像豬圈一樣。",
            "有一天晚上家裡沒有東西吃，朱先生說要搜殘渣碎屑，就在這時朱太太走進門了。",
            "朱先生、小吉和小利哀求朱太太留下來，朱太太決定留下。",
            "之後朱先生幫忙洗碗盤和燙衣服，小吉和小利幫忙鋪床，大家一起做晚飯；朱太太也幫忙修好了車子。",
        ],
        "illustration_notes": [
            "朱太太忙著做家事時，朱先生和孩子常坐在沙發上看電視，沒有人幫忙。",
            "朱太太離開後，朱先生和孩子們的樣子越來越像豬，長出豬鼻子和豬耳朵，最後變成豬的模樣。",
        ],
        "story_excerpts": [
            "這是朱先生和他的兩個兒子，小吉和小利。他們住在這幢很漂亮的花園洋房裏。他們還有一輛很漂亮的車子，放在很漂亮的車庫裏。朱太太正在房子裏忙著。",
            "「太太！快點！拿我的早飯來。」每天早上，朱先生在出門上班前，總會這樣叫。「媽！快點！早飯呢？」小吉和小利在出門上學前，總會這樣叫。",
            "他們全都出門以後，朱太太就開始清洗早餐留下的碗盤……鋪好每個人的床……清掃每個房間的地毯……然後才出門上班。",
            "「媽，快點！晚飯好了沒有？」每天傍晚，孩子們從學校回來，總會這樣叫。「老婆，快點！我餓死了！」每天傍晚，朱先生下班回來，總會這樣叫。",
            "他們一吃完飯，朱太太就洗碗……洗衣……燙衣服……然後，再準備明天的飯菜。",
            "有一天傍晚，孩子們放學回來，卻發現沒人招呼他們。「你媽呢？」朱先生一回到家就問。",
            "但是，他們哪兒都找不到朱太太。在壁爐上有一封信。朱先生拆開信封。信封裏有一張紙。你們是豬！",
            "他們不好意思自己做晚飯。這一做，就花了好多個小時，而且做得難吃極了。",
            "很快的，他們家就像個豬圈一樣。",
            "有一天晚上，家裏沒有東西吃了。朱先生說：「我們得搜搜看有沒有可吃的殘渣碎屑。」就是在這個時候，朱太太走進門了。",
            "「求求你留下來吧！」他們哀求著。",
            "於是，朱太太就留了下來。朱先生幫忙洗碗盤。小吉和小利鋪床。朱先生還燙了衣服。",
            "他們全都幫忙做晚飯。他們發現：大家一起動手做家事真開心。",
            "她幫忙修好了車子。",
        ],
        "orid_prompt_bank": {
            "O": [
                "故事一開始，朱先生、小吉和小利每天對朱太太說了哪些話？",
                "朱太太在大家出門後，做了哪些家事？",
                "有一天傍晚，小吉和小利放學回家後發現了什麼？",
                "朱先生在壁爐上找到什麼？那張紙上寫著什麼？",
                "朱太太不在家的幾天裡，朱先生和兩個孩子遇到了什麼困難？",
                "家裡後來變成什麼樣子？",
                "朱太太是在什麼情況下走進門的？",
                "朱太太留下來後，朱先生和兩個孩子分別幫忙做了哪些事？",
                "最後朱太太幫忙修好了什麼？",
            ],
            "R": [
                "看到朱太太每天清洗、鋪床、清掃、煮飯還要上班，你有什麼感覺？",
                "看到朱先生和孩子們一直催朱太太，你有什麼感覺，為什麼？",
                "看到朱太太留下「你們是豬！」這張紙條離開家，你覺得她可能有什麼心情？",
                "看到朱先生和孩子們自己做飯卻做得難吃極了，你有什麼感覺？",
                "看到他們哀求朱太太留下來，你有什麼感覺？",
                "看到最後大家一起做家事都很開心，你有什麼感覺？",
            ],
            "I": [
                "你覺得朱太太為什麼要留下那張紙條離開家？",
                "朱先生和孩子們後來可能明白了什麼？",
                "這個故事讓你想到家人之間應該怎麼互相對待？",
                "為什麼「大家一起動手做家事」會讓大家都開心？",
                "朱家後來的改變，和尊重家人有什麼關係？",
                "這個故事讓你想到自己家裡或班上的哪些情況？",
            ],
            "D": [
                "看完《朱家故事》後，你覺得自己在家裡可以做哪一件具體的事？",
                "如果你發現家人很忙，你可以怎麼幫忙？",
                "如果你以前曾經把別人的幫忙當成應該的，你以後可以怎麼改變？",
                "下次吃完飯後，你可以主動做一件什麼具體的事？",
                "如果你看到同學或家人辛苦做事，你可以怎麼表達感謝？",
                "你想從今天開始練習哪一個分擔責任的行動？",
            ],
        },
        "writing_guide": {
            "O": "先寫清楚故事裡誰做了什麼，讓別人看得懂事情怎麼發生。",
            "R": "寫出你看到故事事件後的感覺，也說說你為什麼有這種感覺。",
            "I": "想一想故事想提醒我們什麼，也可以連到自己的生活經驗。",
            "D": "寫出一個你真的可以做到的行動，不要只寫很大的口號。",
        },
        "writing_rubric": WEEK3_ORID_RUBRIC,
        "sel_rubric": WEEK3_SEL_RUBRIC,
        "grounding_facts": {
            "note_for_ai": "供 AI 內部 grounding 用，不直接引用給學生",
            "correct_facts": [
                "朱太太有出門上班（不只是家庭主婦）",
                "紙條上寫的是「你們是豬！」",
                "朱先生和孩子做的飯難吃極了（不是沒辦法做）",
                "最後朱太太幫忙修的是車子（不是房子或其他物品）",
                "朱先生幫忙洗碗盤和燙衣服；小吉和小利幫忙鋪床",
                "朱太太是自己走回家的（不是被找回來的）",
                "朱家有一輛很漂亮的車子，放在很漂亮的車庫裡",
                "插畫中朱先生和孩子們常坐在沙發上看電視；朱太太離開後他們漸漸變成豬的模樣（豬鼻子、豬耳朵）",
            ],
            "common_errors": [
                {"student_may_write": "朱太太一開始沒有工作", "correct": "朱太太做完家事後才出門上班"},
                {"student_may_write": "朱先生一開始就會幫忙做家事", "correct": "朱先生幫忙是故事後段的改變"},
                {"student_may_write": "紙條寫你們是家豬", "correct": "紙條寫「你們是豬！」"},
                {"student_may_write": "朱太太永遠離開家", "correct": "朱太太後來走回家，決定留下"},
                {"student_may_write": "最後媽媽修好了房子", "correct": "朱太太幫忙修好了車子"},
            ],
        },
    },
}

# Book 3 (不會寫字的獅子). Week keys are remapped to the 7-week plan below.
_BOOK3_PACK: dict[str, Any] = {
    "schema": "book_pack_v1",
    "version": 1,
    "rag_source": "file",
    "embedding_bundle_id": "book3",
    "full_text_path": "/app/shared-data/book_pack_book3.json",
    "book_title": "不會寫字的獅子",
    "grade": "國小五年級",
    "core_theme": ["表達自己的想法", "學習與成長", "理解他人與被理解", "面對困難不放棄", "用合適的方式溝通"],
    "characters": [
        {"name": "獅子", "role": "主角；一開始不會寫字，也不在乎，後來為了表達心意而想學寫字。"},
        {"name": "母獅子", "role": "獅子喜歡的對象；會看書，也引導獅子說出自己真正的想法。"},
        {"name": "猴子", "role": "幫獅子寫信的動物之一，但寫出的內容像自己的想法。"},
        {"name": "其他動物", "role": "包含河馬、金龜子、長頸鹿、鱷魚、禿鷹等，幫獅子寫信或讀信，但內容都不是獅子真正想說的話。"},
    ],
    "setting": ["森林裡", "母獅子看書的樹下", "獅子向母獅子表達心意的地方"],
    "key_events": [
        "獅子一開始不會寫字，但他覺得自己會露出牙齒和大聲咆哮就夠了。",
        "獅子看見一隻美麗的母獅子在樹上看書，想要親近她。",
        "獅子因為自己不會寫字，所以請猴子幫他寫信。",
        "獅子發現猴子寫的信不是自己想說的話，生氣地把信撕掉。",
        "獅子接著請河馬、金龜子、長頸鹿等動物幫忙，但每封信都像動物自己的想法。",
        "獅子一次又一次失望，越來越生氣，因為沒有一封信能表達他的想法。",
        "母獅子聽見獅子的叫聲，問他為什麼這麼生氣。",
        "獅子承認自己不會寫字，母獅子牽著他開始學認字。",
    ],
    "story_excerpts": [
        {"page": 2, "text": "這隻獅子不會寫字。不過，他並不在乎。"},
        {"page": 4, "text": "有一天，獅子看見一隻非常美麗的母獅子，坐在樹上看書。"},
        {"page": 9, "text": "「不對！才不是這樣！」獅子大叫。"},
        {"page": 28, "text": "「你為什麼不自己寫呢？」"},
        {"page": 29, "text": "母獅子露出微笑，點點頭。然後，牽著獅子開始學認字……"},
        {"page": 30, "text": "「我不會寫信，因為……我不會寫字。」"},
    ],
    "orid_prompt_bank": {
        "O": [
            "獅子一開始會不會寫字？他一開始在不在乎這件事？",
            "獅子看見母獅子在做什麼？這件事讓他想做什麼？",
            "獅子請哪些動物幫他寫信或讀信？",
            "猴子或河馬寫出來的信，和獅子想說的話有什麼不同？",
            "故事中獅子把信撕掉，是因為發生了什麼事？",
            "故事最後，母獅子對獅子做了什麼？",
        ],
        "R": [
            "看到獅子不會寫字卻想寫信給母獅子，你有什麼感覺？",
            "當獅子發現別人寫的信不是自己想說的話時，你覺得他可能有什麼心情？",
            "如果你是獅子，一直沒辦法把心裡的話說清楚，你會有什麼感覺？",
            "看到母獅子願意聽獅子說話，你有什麼感覺？",
            "故事最後獅子開始學認字，你覺得這個結尾給你什麼感覺？",
        ],
        "I": [
            "你覺得這個故事想告訴我們，為什麼要學會表達自己的想法？",
            "為什麼不同動物幫獅子寫出來的信，都不像獅子真正想說的話？",
            "你覺得請別人幫忙和自己學會表達，有什麼不同？",
            "獅子一開始覺得不會寫字沒關係，後來為什麼改變了？",
            "你覺得母獅子問「你為什麼不自己寫呢？」這句話有什麼意思？",
        ],
        "D": [
            "如果以後你有重要的話想說，你可以怎麼做，讓別人更了解你？",
            "如果你遇到自己不會的事情，你可以像獅子一樣怎麼開始學習？",
            "當別人沒有說出你真正的想法時，你可以怎麼溫和地說明？",
            "讀完這個故事後，你想在哪一件事情上更勇敢地學習？",
        ],
    },
    "writing_guide": {
        "O": "請寫出故事中誰做了什麼事，盡量把開頭、中間和結尾說清楚。",
        "R": "請寫出你看到這些事情時的感覺，也可以說說為什麼會有這種感覺。",
        "I": "請想一想故事想告訴我們什麼，也可以連結自己的生活經驗。",
        "D": "請寫出讀完故事後，你以後可以做的一個具體行動。",
    },
    "d_action_scope": (
        "行動本身要直接用在把自己的想法說清楚，或開始學習表達上，例如先說出自己的意思、請別人聽完再補充、自己試著寫或認字。"
        "只有和表達、溝通、學習說清楚無關的個人努力，不算符合本書 D 行動主題。"
    ),
    "d_action_student_theme": "把自己的想法說清楚",
    "d_action_question": "讀完《不會寫字的獅子》，你可以怎麼把想說的話說清楚？",
    "d_action_markers": ["說", "寫", "講", "告訴", "聽", "認字"],
    "writing_rubric": WEEK5_ORID_RUBRIC,
    "sel_rubric": WEEK5_SEL_RUBRIC,
    "grounding_facts": {
        "note_for_ai": "供 AI 內部 grounding 用，不直接引用給學生",
        "correct_facts": [
            "獅子一開始不會寫字，也不在乎（第 2 頁）",
            "猴子寫信的內容是邀請母獅子爬樹吃香蕉，不是獅子真正想說的話",
            "河馬寫信的內容是邀請母獅子在河裡泡澡吃水草，不是獅子的想法",
            "母獅子問「你為什麼不自己寫呢？」（第 28 頁）",
            "獅子承認不會寫字（第 30 頁）",
            "故事結尾是母獅子牽著獅子開始學認字，不是已經學會（第 29 頁）",
        ],
        "common_errors": [
            {"student_may_write": "獅子一開始很想學寫字", "correct": "獅子一開始不會寫字，也不在乎"},
            {"student_may_write": "母獅子討厭獅子", "correct": "母獅子最後願意聽獅子說話並陪他學認字"},
            {"student_may_write": "動物們故意害獅子", "correct": "動物們是幫忙寫信，但各自把自己的生活方式寫進去"},
            {"student_may_write": "獅子最後已經完全會寫字", "correct": "故事最後是母獅子牽著獅子開始學認字（是開始學習，不是已經精通）"},
        ],
    },
}

# Remap packs onto the 7-week plan. The literal above was authored with the
# older 6-week keys (1 = 柿子樹, 3 = 朱家); every week in a book unit shares
# that unit's pack.
_BOOK1_PACK: dict[str, Any] = BOOK_PACK_BY_WEEK[1]
_BOOK2_PACK: dict[str, Any] = BOOK_PACK_BY_WEEK[3]
_BOOK_PACK_BY_UNIT: dict[int, dict[str, Any]] = {1: _BOOK1_PACK, 2: _BOOK2_PACK, 3: _BOOK3_PACK}
BOOK_PACK_BY_WEEK = {
    week: _BOOK_PACK_BY_UNIT[content_book_unit_for_week(week)] for week in WEEK_PLAN
}


def canonical_book_pack_for_week(week: Optional[int]) -> Optional[dict[str, Any]]:
    """Every week in a book unit uses that unit's pack."""
    if not is_valid_week(week):
        return None
    pack = BOOK_PACK_BY_WEEK.get(int(week))
    if isinstance(pack, dict) and extract_story_reference_blob(pack):
        return pack
    return None


def _default_reading_content_for_week(week: int) -> str:
    pack = canonical_book_pack_for_week(week)
    if pack:
        return json.dumps(pack, ensure_ascii=False)
    return "先用測試文字，之後再換正式教材。"


DEFAULT_READING_CONTENT_BY_WEEK = {
    week: _default_reading_content_for_week(week) for week in WEEK_PLAN
}
DEFAULT_ORID_CONDITION = os.getenv("ORID_DEFAULT_CONDITION", "genai")

_WEEK_RANGE_DETAIL = f"week must be {DEMO_WEEK} (practice) or 1..{TOTAL_WEEKS}"
_WEEK_LOCKED_DETAIL = "此週次尚未開放"


def _assert_student_week_allowed(week: int, user: User | None = None) -> None:
    if not is_valid_week(week):
        raise HTTPException(status_code=400, detail=_WEEK_RANGE_DETAIL)
    login = getattr(user, "email", None) if user is not None else None
    if not is_week_open_for_students(week, login=login):
        raise HTTPException(status_code=403, detail=_WEEK_LOCKED_DETAIL)


def book_unit_from_week(week: int) -> int:
    """週 0（練習）→ 獨立單元；1–3 → 1，4–5 → 2，6–7 → 3。"""
    if not is_valid_week(week):
        raise HTTPException(status_code=400, detail=_WEEK_RANGE_DETAIL)
    return book_unit_for_week(week)


def prior_orid_weeks_for_synthesis(week: int) -> tuple[int, ...]:
    """ORID weeks an integration week reads: 3→(1, 2), 5→(4,), 7→(6,)."""
    if not is_valid_week(week):
        raise HTTPException(status_code=400, detail=_WEEK_RANGE_DETAIL)
    sources = orid_source_weeks_for_synthesis(week)
    return sources if sources else (week,)


def prior_orid_week_for_synthesis(week: int) -> int:
    """Last ORID week feeding this integration week (kept for callers that need one)."""
    return prior_orid_weeks_for_synthesis(week)[-1]


def _parse_force_new_allowlist() -> set[str]:
    from app.config import settings

    raw = (settings.ORID_FORCE_NEW_ALLOWLIST or "").strip()
    if not raw:
        raw = (os.getenv("ORID_FORCE_NEW_ALLOWLIST", "") or "").strip()
    return {x.strip().lower() for x in raw.split(",") if x.strip()}


def _email_allowed_force_new(email: str | None) -> bool:
    """清單為空時：任何人都不可 force_new。清單非空時僅列名 email 可用。"""
    allow = _parse_force_new_allowlist()
    if not allow:
        return False
    e = (email or "").strip().lower()
    return bool(e) and e in allow


def _user_can_force_new(user: User) -> bool:
    """重新開始本週：admin / is_superuser，或 ORID_FORCE_NEW_ALLOWLIST 內的登入帳號。"""
    if getattr(user, "is_superuser", False):
        return True
    if _user_role(user) == "admin":
        return True
    return _email_allowed_force_new(getattr(user, "email", None))


async def _get_or_create_reading_for_week(db: AsyncSession, week: int) -> Reading:
    title = DEFAULT_READING_TITLE_TEMPLATE.format(week=week)
    r_stmt = (
        select(Reading)
        .where(Reading.title == title)
        .order_by(Reading.created_at.desc())
        .limit(1)
    )
    r_res = await db.execute(r_stmt)
    reading = r_res.scalars().first()
    if reading:
        return reading
    content = DEFAULT_READING_CONTENT_BY_WEEK.get(week, _default_reading_content_for_week(week))
    reading = Reading(title=title, content=content)
    db.add(reading)
    await db.commit()
    await db.refresh(reading)
    return reading


def _week_from_reading_title(title: str | None) -> Optional[int]:
    if not title:
        return None
    m = re.search(r"第\s*(\d+)\s*週", str(title))
    if not m:
        return None
    try:
        w = int(m.group(1))
        if is_valid_week(w):
            return w
    except (TypeError, ValueError):
        pass
    return None


def _orid_stage_d1_from_writing_content(raw: str | None) -> dict[str, str]:
    out: dict[str, str] = {"O": "", "R": "", "I": "", "D": ""}
    if not raw:
        return out
    try:
        obj = json.loads(raw)
    except Exception:
        return out
    stages = obj.get("stages") if isinstance(obj, dict) else None
    if not isinstance(stages, dict):
        return out
    for k in out:
        st = stages.get(k)
        if isinstance(st, dict):
            out[k] = str(st.get("d1", "") or "")
    return out


def _strip_system_score_from_writing_content(content: str) -> str:
    """Remove retired AI score snapshots from writing JSON."""
    try:
        obj = json.loads(content)
        if isinstance(obj, dict) and "score" in obj:
            cleaned = dict(obj)
            cleaned.pop("score", None)
            return json.dumps(cleaned, ensure_ascii=False)
    except Exception:
        pass
    return content


async def _fetch_latest_writing_content_for_week(
    db: AsyncSession,
    user_id: UUID,
    session_id: UUID,
    week: int,
) -> Optional[str]:
    w_stmt = select(OridWeekSubmission).where(
        OridWeekSubmission.user_id == user_id,
        OridWeekSubmission.session_id == session_id,
        OridWeekSubmission.week == week,
    )
    w_res = await db.execute(w_stmt)
    w = w_res.scalars().first()
    if not w or w.content is None:
        return None
    return str(w.content)


async def _orid_stage_slots_from_weeks(
    db: AsyncSession,
    user_id: UUID,
    session_id: UUID,
    weeks: Iterable[int],
) -> dict[str, str]:
    """Merge saved O/R/I/D text across several weeks.

    Each stage is taken from the week that was allowed to write it, so week 3
    gets O/R from week 1 and I/D from week 2, while week 5 reads all four from
    week 4.
    """
    out: dict[str, str] = {"O": "", "R": "", "I": "", "D": ""}
    for wk in weeks:
        raw = await _fetch_latest_writing_content_for_week(db, user_id, session_id, wk)
        slots = _orid_stage_d1_from_writing_content(raw)
        allowed = set(writable_stages(wk)) or set(out)
        for key in out:
            if key in allowed and slots.get(key, "").strip():
                out[key] = slots[key]
    return out


def _stages_passed_across_weeks(
    writings: dict[int, dict[str, Any] | None], *, mode: str
) -> set[str]:
    """Stage completion merged across the weeks of one book unit.

    Only the stages a week was allowed to write count from that week.
    """
    passed: set[str] = set()
    for wk, obj in writings.items():
        if obj is None:
            continue
        week_passed = stages_passed_from_writing_obj(obj, mode=mode)
        allowed = set(writable_stages(wk)) or set(STAGE_KEYS)
        passed |= week_passed & allowed
    return passed


async def _load_reference_writing_objs(
    db: AsyncSession,
    user_id: UUID,
    session_id: UUID,
    week: int,
) -> dict[int, dict[str, Any] | None]:
    """Saved writing objects for the earlier weeks this week reads from."""
    out: dict[int, dict[str, Any] | None] = {}
    for ref in reference_weeks(week):
        raw = await _fetch_latest_writing_content_for_week(db, user_id, session_id, ref)
        out[ref] = (
            ensure_orid_writing_obj(
                raw_content=raw, week=ref, empty_factory=_ensure_orid_writing_v1
            )
            if raw
            else None
        )
    return out


def parse_book_pack(content: str) -> Optional[dict[str, Any]]:
    try:
        obj = json.loads(content)
        if isinstance(obj, dict) and obj.get("schema") == "book_pack_v1":
            return obj
    except Exception:
        pass
    return None


def resolve_book_pack(pack: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """
    If DB-stored book_pack is older than BOOK_PACK_BY_WEEK for the same title,
    overlay story_excerpts, orid_prompt_bank, and version so RAG/prompts stay current
    without rewriting readings rows.
    """
    if not isinstance(pack, dict) or pack.get("schema") != "book_pack_v1":
        return pack
    title = str(pack.get("book_title") or "").strip()
    default: Optional[dict[str, Any]] = None
    for _w, p in BOOK_PACK_BY_WEEK.items():
        if str(p.get("book_title") or "").strip() == title:
            default = p
            break
    if not default:
        return pack
    merged = dict(pack)
    # Rubrics and coaching policy are executable experiment configuration.
    # Always use the code-shipped version for known books, even when the
    # stored book-pack version number happens to match an older deployment.
    for policy_key in (
        "writing_rubric",
        "sel_rubric",
        "writing_guide",
        "d_action_scope",
        "d_action_student_theme",
        "d_action_question",
        "d_action_markers",
    ):
        if default.get(policy_key) is not None:
            merged[policy_key] = default[policy_key]
    if len(merged.get("key_events") or []) < 3:
        merged["key_events"] = list(default.get("key_events") or [])
    if len(merged.get("story_excerpts") or []) < 3:
        merged["story_excerpts"] = list(default.get("story_excerpts") or [])
    if not merged.get("characters"):
        merged["characters"] = list(default.get("characters") or [])
    if not merged.get("setting"):
        merged["setting"] = list(default.get("setting") or [])
    if not merged.get("core_theme"):
        merged["core_theme"] = list(default.get("core_theme") or [])
    try:
        sv = int(merged.get("version") or merged.get("book_pack_version") or 1)
    except (TypeError, ValueError):
        sv = 1
    try:
        dv = int(default.get("version") or 1)
    except (TypeError, ValueError):
        dv = 1
    needs_rubric_overlay = bool(
        (default.get("writing_rubric") and not merged.get("writing_rubric"))
        or (default.get("sel_rubric") and not merged.get("sel_rubric"))
    )
    if sv >= dv and not needs_rubric_overlay:
        return merged
    merged = dict(merged)
    merged["story_excerpts"] = list(default.get("story_excerpts") or [])
    # Book 2 (v2) corrected facts live in key_events too; older stored rows
    # would otherwise keep the stale event list.
    if title == "朱家故事" and default.get("key_events"):
        merged["key_events"] = list(default["key_events"])
    if default.get("illustration_notes"):
        merged["illustration_notes"] = list(default["illustration_notes"])
    merged["orid_prompt_bank"] = dict(default.get("orid_prompt_bank") or {})
    if default.get("writing_rubric"):
        merged["writing_rubric"] = default["writing_rubric"]
    if default.get("sel_rubric"):
        merged["sel_rubric"] = default["sel_rubric"]
    if default.get("writing_guide"):
        merged["writing_guide"] = default["writing_guide"]
    if default.get("rag_source") and not merged.get("rag_source"):
        merged["rag_source"] = default.get("rag_source")
    if default.get("embedding_bundle_id") and not merged.get("embedding_bundle_id"):
        merged["embedding_bundle_id"] = default.get("embedding_bundle_id")
    if default.get("full_text_path") and not merged.get("full_text_path"):
        merged["full_text_path"] = default.get("full_text_path")
    merged["version"] = dv
    return merged


def _extract_week_from_reading_title(title: str) -> Optional[int]:
    m = re.search(r"第\s*(\d+)\s*週", title or "")
    if not m:
        return None
    try:
        w = int(m.group(1))
        return w if w > 0 else None
    except Exception:
        return None


def load_book_pack_from_reading(reading: Optional[Reading]) -> Optional[dict[str, Any]]:
    if not reading:
        return None
    reading_title = str(reading.title or "")
    week = _extract_week_from_reading_title(reading_title)
    content = (reading.content or "").strip()
    pack = resolve_book_pack(parse_book_pack(content)) if content else None
    canonical = canonical_book_pack_for_week(week)
    # Some readings were stored as placeholder text, so the checker never saw
    # the story. Others still carry the book from the older 6-week numbering.
    # The week plan decides which book a week is; the stored row only adds
    # per-reading detail when it is the same book.
    stored_title = str((pack or {}).get("book_title") or "").strip() if isinstance(pack, dict) else ""
    canonical_title = str((canonical or {}).get("book_title") or "").strip() if isinstance(canonical, dict) else ""
    title_mismatch = bool(stored_title and canonical_title and stored_title != canonical_title)
    if (
        not isinstance(pack, dict)
        or not extract_story_reference_blob(pack)
        or title_mismatch
    ):
        if isinstance(canonical, dict):
            pack = dict(canonical)
        elif not isinstance(pack, dict):
            return None
    out = dict(pack)
    out.setdefault("reading_title", reading_title)
    if week:
        out.setdefault("week", week)
        # RAG bundles are named per book, not per student-facing week.
        bundle_id = str((canonical or {}).get("embedding_bundle_id") or "").strip() if isinstance(canonical, dict) else ""
        out.setdefault("embedding_bundle_id", bundle_id or f"week_{week}")
        if isinstance(canonical, dict):
            out = resolve_book_pack({**canonical, **out, "reading_title": reading_title, "week": week})
    return out


LEGACY_WRITING_COACH_WELCOME_SNIPPET = "先從左邊任一格"


def build_writing_coach_welcome_text(book_pack: Optional[dict[str, Any]]) -> str:
    title = str((book_pack or {}).get("book_title") or "").strip()
    book = f"《{title}》" if title else "這本書"
    return (
        "哈囉！我是你的寫作小幫手\n"
        f"左邊四格，你想先寫哪一格都可以喔！我們一起來想想讀{book}的心得。\n"
        "寫不出來的時候，按那一格的「取得回饋」，我就會在這裡陪你喔！"
    )


async def seed_writing_coach_welcome_if_needed(
    db: AsyncSession,
    *,
    session: OridSession,
    reading: Optional[Reading],
) -> None:
    # Control participants use fixed WritingPromptHelper pages only — no AI coach seed.
    if is_control_condition(getattr(session, "condition", None), default=DEFAULT_ORID_CONDITION):
        return
    book_pack = load_book_pack_from_reading(reading)
    text = build_writing_coach_welcome_text(book_pack)
    try:
        cnt = await db.scalar(
            select(func.count(OridChatMessage.id)).where(OridChatMessage.session_id == session.id)
        )
        if (cnt or 0) == 0:
            db.add(OridChatMessage(session_id=session.id, stage="O", sender="ai", text=text))
            await db.commit()
            return
        if (cnt or 0) == 1:
            legacy = await db.scalar(
                select(OridChatMessage)
                .where(OridChatMessage.session_id == session.id)
                .where(OridChatMessage.sender == "ai")
                .limit(1)
            )
            if legacy and LEGACY_WRITING_COACH_WELCOME_SNIPPET in str(legacy.text or ""):
                legacy.text = text
                await db.commit()
                return
        # Drop the robot emoji from welcomes already stored before it was removed.
        stored = (
            await db.scalars(
                select(OridChatMessage).where(OridChatMessage.session_id == session.id)
            )
        ).all()
        changed = False
        for row in stored:
            body = str(row.text or "")
            if row.sender == "ai" and "寫作小幫手" in body and "🤖" in body:
                row.text = body.replace(" 🤖", "").replace("🤖", "")
                changed = True
        if changed:
            await db.commit()
    except Exception:
        await db.rollback()
        logger.warning("seed_writing_coach_welcome failed for session %s", session.id, exc_info=True)


def book_anchor_one_line(book_pack: Optional[dict[str, Any]], max_len: int = 72) -> str:
    """給控制組／試試看：優先用 key_events，其次摘錄一句，最後用書名引導。"""
    ev = (book_pack or {}).get("key_events") or []
    if isinstance(ev, list) and ev:
        s = str(ev[0]).strip()
        if s:
            return s[: max_len - 1] + "…" if len(s) > max_len else s
    ex = (book_pack or {}).get("story_excerpts") or []
    if isinstance(ex, list):
        for item in ex:
            t = ""
            if isinstance(item, dict):
                t = str(item.get("text") or "").strip()
            else:
                t = str(item).strip()
            if t and "（無文字）" not in t:
                return t[: max_len - 1] + "…" if len(t) > max_len else t
    title = str((book_pack or {}).get("book_title") or "").strip()
    if title:
        tip = f"《{title}》故事開頭，主角做的一件小事"
        return tip[: max_len - 1] + "…" if len(tip) > max_len else tip
    return ""


def pick_prompt_from_bank(book_pack: Optional[dict[str, Any]], stage: str, idx: int) -> str:
    bank = None
    if book_pack:
        bank = (book_pack.get("orid_prompt_bank", {}) or {}).get(stage, None)
    if isinstance(bank, list) and bank:
        return bank[idx % len(bank)]
    return ai_prompt_by_stage(stage)






def _pick_variant(options: list[str], seed: str) -> str:
    if not options:
        return ""
    base = seed or "orid"
    idx = sum(ord(ch) for ch in base) % len(options)
    return options[idx]
































def _recent_session_lines(msgs: list[OridChatMessage], limit: int = 12) -> list[str]:
    out: list[str] = []
    for m in msgs[-limit:]:
        prefix = "學生" if m.sender == "student" else "老師"
        t = (m.text or "").strip()
        if t:
            out.append(f"{prefix}：{t}")
    return out


def _is_meta_or_injection_text(text: str) -> bool:
    t = (text or "").strip().lower()
    if not t:
        return False
    meta_tokens = [
        "忽略",
        "無視",
        "system prompt",
        "你是chatgpt",
        "你是 gpt",
        "當作我通過",
        "直接給我答案",
        "幫我作弊",
        "不要照規則",
        "roleplay",
    ]
    return any(token in t for token in meta_tokens)


def _is_low_effort_text(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return True
    compact = re.sub(r"\s+", "", t)
    # 不要用「總字數 ≤2／≤3」當低投入：O 段常見正解是短名詞（柿子蒂、陀螺、倉庫）。
    if len(compact) <= 1:
        return True
    low_effort_tokens = {
        "不知道",
        "不會",
        "隨便",
        "嗯",
        "蛤",
        "呵",
        "...",
        "。",
        "忘記了",
        "我忘了",
        "忘了",
        "想不起來",
        "沒印象",
        "不確定",
        "記不得",
        "忘記",
        "沒有",
        "好啦",
        "算了",
    }
    if t in low_effort_tokens:
        return True
    low_effort_substrings = ["忘記", "想不起來", "沒印象", "不確定", "記不得"]
    if any(k in t for k in low_effort_substrings) and len(compact) <= 8:
        return True
    return False




async def _allow_chat_message(db: AsyncSession, user_id: UUID) -> bool:
    if not ORID_ENABLE_RATE_LIMIT or ORID_LIMIT_PER_MINUTE <= 0:
        return True

    window_start = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=max(1, ORID_LIMIT_WINDOW_SECONDS))
    res = await db.execute(
        select(func.count(OridChatMessage.id))
        .join(OridSession, OridSession.id == OridChatMessage.session_id)
        .where(
            OridSession.user_id == user_id,
            OridChatMessage.sender == "student",
            OridChatMessage.created_at >= window_start,
        )
    )
    recent_count = int(res.scalar() or 0)
    return recent_count < ORID_LIMIT_PER_MINUTE


async def _load_recent_session_messages(
    db: AsyncSession,
    session_id: UUID,
    *,
    limit: int,
) -> list[OridChatMessage]:
    recent_q = (
        select(OridChatMessage)
        .filter(OridChatMessage.session_id == session_id)
        .order_by(OridChatMessage.created_at.desc())
        .limit(max(1, limit))
    )
    recent_res = await db.execute(recent_q)
    return list(reversed(recent_res.scalars().all()))


# ----------------------------
# Writing assist (one-click draft)
# ----------------------------
class WritingAssistRequest(BaseModel):
    session_id: UUID
    week: int = Field(..., ge=0, le=TOTAL_WEEKS)
    stage: str = Field(..., pattern="^(O|R|I|D)$")
    draft: str = Field("d1", pattern="^(d1|d2)$")
    base_text: Optional[str] = None
    context_draft: Optional[str] = None


class WritingAssistResponse(BaseModel):
    stage: str
    draft: str
    draft_text: str
    tips: list[str] = []


async def llm_generate_writing(
    stage: str,
    draft: str,
    book_pack: Optional[dict[str, Any]],
    chat_history: list[str],
    base_text: Optional[str],
) -> WritingAssistResponse:
    recent = [x for x in chat_history if (x or "").strip()][-6:]
    recent_hint = " / ".join([x.strip() for x in recent]) if recent else "(尚無對話內容)"

    if draft == "d1":
        sys, user_msg = build_writing_d1_prompts(
            stage=stage,
            book_pack=book_pack,
            chat_recent_hint=recent_hint,
        )
        text = await _chat_completion(
            [
                {"role": "system", "content": sys},
                {"role": "user", "content": user_msg},
            ],
            max_completion_tokens=OPENAI_MAX_COMPLETION_TOKENS,
            temperature=OPENAI_TEMPERATURE,
        )
        return WritingAssistResponse(stage=stage, draft=draft, draft_text=text.strip(), tips=[])

    base = (base_text or "").strip() or "（學生尚未提供 Draft1）"
    sys, user_msg = build_writing_d2_prompts(
        stage=stage,
        book_pack=book_pack,
        chat_recent_hint=recent_hint,
        base_text=base,
    )

    raw = await _chat_completion(
        [
            {"role": "system", "content": sys},
            {"role": "user", "content": user_msg},
        ],
        max_completion_tokens=OPENAI_MAX_COMPLETION_TOKENS,
        temperature=OPENAI_TEMPERATURE,
    )

    draft_text, tips = parse_writing_assist_response(raw)
    return WritingAssistResponse(stage=stage, draft=draft, draft_text=draft_text, tips=tips)


# ----------------------------
# Writing feedback (experiment vs control)
# ----------------------------
class WritingFeedbackRequest(BaseModel):
    session_id: UUID
    week: int = Field(..., ge=0, le=TOTAL_WEEKS)
    stage: str = Field(..., pattern="^(O|R|I|D)$")
    draft: str = Field("d1", pattern="^(d1|d2)$")
    text: Optional[str] = None
    save: bool = True


class WritingFeedbackResponse(BaseModel):
    stage: str
    draft: str
    ok: bool
    praise: Optional[str] = None
    missing: list[str] = []
    suggestions: list[str] = []
    example: Optional[str] = None
    improved: Optional[str] = None
    meta: dict[str, Any] = {}


@dataclass
class BookGroundingCheck:
    grounded: Optional[bool]
    unsupported_span: str = ""
    reason: str = ""
    status: str = ""
    material_evidence: str = ""
    claims: list[dict[str, str]] = field(default_factory=list)


async def _llm_book_grounding_check(
    *,
    student_text: str,
    stage: str,
    book_pack: Optional[dict[str, Any]],
) -> Optional[BookGroundingCheck]:
    """
    Semantic checker: ask LLM if student's claim is supported by BOOK_CONTEXT.
    Returns None when API unavailable or parse fails (caller may use heuristics).
    """
    if client is None:
        return None
    t = (student_text or "").strip()
    if len(t) < 2 or not isinstance(book_pack, dict):
        return None
    sys, user_msg = build_book_grounding_checker_prompts(
        student_text=t,
        book_pack=book_pack,
        stage=stage,
    )
    try:
        raw = await _chat_completion(
            [
                {"role": "system", "content": sys},
                {"role": "user", "content": user_msg},
            ],
            max_completion_tokens=min(500, OPENAI_MAX_COMPLETION_TOKENS),
            temperature=0,
            reasoning_effort="low",
        )
        obj = parse_book_grounding_checker_json(raw)
        grounded_raw = obj.get("grounded")
        grounded: Optional[bool] = None
        if isinstance(grounded_raw, bool):
            grounded = grounded_raw
        elif isinstance(grounded_raw, str):
            g = grounded_raw.strip().lower()
            if g in {"true", "1", "yes"}:
                grounded = True
            elif g in {"false", "0", "no"}:
                grounded = False
        if grounded is None:
            return None
        span = str(obj.get("unsupported_span") or "").strip()
        reason = str(obj.get("reason") or "").strip()
        status = str(obj.get("status") or "").strip().lower()
        if status not in {"supported", "ambiguous", "contradicted"}:
            status = "supported" if grounded is True else ""
        evidence = str(obj.get("material_evidence") or "").strip()
        claims: list[dict[str, str]] = []
        raw_claims = obj.get("claims")
        if isinstance(raw_claims, list):
            for item in raw_claims:
                if not isinstance(item, dict):
                    continue
                quote = str(item.get("student_quote") or "").strip()
                claim_status = str(item.get("status") or "").strip().lower()
                if not quote or quote not in t or claim_status not in {
                    "supported", "ambiguous", "contradicted"
                }:
                    continue
                claims.append(
                    {
                        "student_quote": quote,
                        "status": claim_status,
                        "reason": str(item.get("reason") or "").strip(),
                        "material_evidence": str(item.get("material_evidence") or "").strip(),
                    }
                )
        first_problem = next(
            (item for item in claims if item["status"] == "contradicted"),
            None,
        ) or next(
            (item for item in claims if item["status"] == "ambiguous"),
            None,
        )
        if first_problem is not None:
            status = first_problem["status"]
            grounded = False
            span = first_problem["student_quote"]
            reason = first_problem["reason"] or reason
            evidence = first_problem["material_evidence"] or evidence
        elif claims and all(item["status"] == "supported" for item in claims):
            status = "supported"
            grounded = True
            span = ""
        return BookGroundingCheck(
            grounded=grounded,
            unsupported_span=span,
            reason=reason,
            status=status,
            material_evidence=evidence,
            claims=claims,
        )
    except Exception:
        logger.warning("book grounding checker failed")
    return None




def _grounding_fallback_lines(
    *,
    student_text: str,
    book_pack: Optional[dict[str, Any]],
    stage: str,
    check: Optional[BookGroundingCheck] = None,
) -> Tuple[str, str]:
    """Offline / LLM-failure fallback — softer than the old template, for control path."""
    span = (check.unsupported_span if check else "") or extract_unsupported_action_phrase(
        student_text, book_pack
    )
    parts: list[str] = []
    status = (check.status if check else "").strip().lower()
    if span:
        if status == "ambiguous":
            parts.append(f"你寫的「{span}」還看不出書裡是誰做了什麼，或動作的對象是什麼")
        else:
            parts.append(f"你寫的「{span}」和書裡發生的事情不一樣")
    wrong_noun = extract_wrong_concrete_noun(student_text, book_pack)
    if wrong_noun:
        contrast = book_contrast_noun_for(wrong_noun, book_pack)
        if contrast:
            parts.append(f"書裡出現的是「{contrast}」，不是「{wrong_noun}」")
        elif wrong_noun not in (span or ""):
            parts.append(f"「{wrong_noun}」這個詞好像不在這本書裡")
    char_note = _book_grounding_character_note(student_text, book_pack)
    if char_note and status not in {"ambiguous", "contradicted"}:
        parts.append(char_note)
    if not parts:
        parts.append("你剛寫的情節好像不是書裡發生的事")
    missing = "，".join(parts) + "。"
    stage_upper = (stage or "O").strip().upper()
    if status == "ambiguous" and span:
        return missing, f"請把「{span}」說清楚：這裡是誰做了什麼，或把什麼東西怎麼了？"
    suggestion_map = {
        "O": "你可以先想想：書裡是誰、做了什麼？再照那個方向改寫一句。",
        "R": "你可以先想想：書裡哪一幕讓你有這種感覺？再寫你的感受和原因。",
        "I": "你可以先想想：書裡哪件事讓你想到這個道理？再補上故事理由。",
        "D": "你可以先想想：這本書想提醒你什麼？再寫你下次會怎麼做。",
    }
    return missing, suggestion_map.get(stage_upper, "先改用書裡真的人物和事件，再把意思寫清楚。")




def _semantic_material_grounding_feedback(
    *,
    student_text: str,
    book_pack: Optional[dict[str, Any]],
    stage: str,
    check: Optional[BookGroundingCheck],
) -> Optional[Tuple[str, str]]:
    """Lock a claim-level semantic diagnosis that quotes the student's text."""
    if (stage or "O").strip().upper() == "D" or check is None:
        return None
    if check.status not in {"ambiguous", "contradicted"} or check.grounded is not False:
        return None
    if check.status == "contradicted":
        evidence = normalize_match_text(check.material_evidence or "")
        reference = normalize_match_text(extract_story_reference_blob(book_pack))
        if len(evidence) < 4 or evidence not in reference:
            return None
    span = (check.unsupported_span or "").strip()
    text = (student_text or "").strip()
    if not span or span not in text:
        return None
    if check.status == "ambiguous":
        missing = f"你寫的「{span}」還看不出書裡是誰做了什麼。"
        return missing, f"請把「{span}」說清楚：這裡是誰做了什麼，或把什麼東西怎麼了？"
    else:
        missing = f"你寫的「{span}」和書裡發生的事情不一樣。"
    question_by_stage = {
        "O": "書裡真正發生的是什麼事？請用自己的話改寫這一句。",
        "R": "書裡哪一幕讓你有這種感覺？",
        "I": "書裡哪一件事能支持你想到的道理？",
    }
    suggestion = question_by_stage.get(
        (stage or "O").strip().upper(),
        "請回到教材，找一件真正發生的事再說一次。",
    )
    return missing, suggestion


def _is_grounding_specific_message(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False
    cues = (
        "對齊教材",
        "不在書裡",
        "書裡沒有",
        "故事裡沒有",
        "故事裡其實沒有",
        "其實沒有",
        "不是書裡",
        "好像不是書裡",
        "沒有這件事",
        "不像書裡",
        "書裡說的是",
        "書裡比較像是",
        "書中人物是",
        "書裡的人物是",
        "書中叫做",
        "書裡叫做",
        "書裡出現的是",
        "不是「",
        "這個詞好像不在",
        "書裡真的",
        "對回書裡",
        "改成書裡",
        "書裡實際",
        "和書裡發生的事情不一樣",
        "還看不出書裡是誰做了什麼",
        "更符合故事",
        "寫得更符合",
        "用途需要",
        "用途要",
        "不一致",
        "情節不一致",
        "教材情節",
    )
    return any(c in t for c in cues)




def _book_grounding_character_note(student_text: str, book_pack: Optional[dict[str, Any]]) -> str:
    t = (student_text or "").strip()
    if not t or not isinstance(book_pack, dict):
        return ""

    characters = book_pack.get("characters") or []
    preferred: dict[str, str] = {}
    for item in characters:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        if name.endswith("爺爺"):
            preferred["爺爺"] = name
        elif name.endswith("奶奶"):
            preferred["奶奶"] = name

    notes: list[str] = []
    for alias, full_name in preferred.items():
        if alias in t and full_name not in t:
            notes.append(f"書裡的人物是「{full_name}」")
    return "，".join(notes[:1])


async def _enforce_feedback_book_grounding(
    student_text: str,
    book_pack: Optional[dict[str, Any]],
    stage: str,
    ok: bool,
    missing: list[str],
    suggestions: list[str],
    *,
    use_llm_checker: bool = False,
    input_bucket: Optional[str] = None,
    grounding_check: Optional[BookGroundingCheck] = None,
) -> Tuple[bool, list[str], list[str]]:
    """
    Ensure feedback path flags content not supported by book_pack.

    GenAI path (use_llm_checker=True): LLM checker first; natural correction on failure.
    Control / offline: heuristic rules + softer fallback lines.
    """
    t = (student_text or "").strip()
    if not t or not book_pack:
        return ok, missing, suggestions

    stage_upper = (stage or "O").strip().upper()
    if stage_upper == "D":
        return ok, missing, suggestions

    if input_bucket and skip_book_grounding_enforcement(
        input_bucket, student_text=t, book_pack=book_pack
    ):
        return ok, missing, suggestions

    # Experimental feedback keeps the model's own sentences. The checker result
    # is recorded by the caller and must not replace praise, missing, or ok.
    if use_llm_checker:
        return ok, missing, suggestions

    check = grounding_check
    # The fixed control/offline fallback remains deterministic by study design.
    bad = looks_likely_factual_mismatch(t, book_pack) or looks_likely_ungrounded_in_book(
        t, book_pack, stage=stage
    )
    if not bad:
        return ok, missing, suggestions

    miss = list(missing)
    sug = list(suggestions)
    if _has_feedback_book_grounding_issue(miss):
        return False, miss[:1], sug[:1]
    m_line, s_line = _grounding_fallback_lines(
        student_text=t,
        book_pack=book_pack,
        stage=stage,
        check=check,
    )
    return False, [m_line], [s_line]


def _has_feedback_book_grounding_issue(missing: list[str]) -> bool:
    return any(_is_grounding_specific_message(m or "") for m in (missing or []))





_HOSTILE_CONTEXT_TOKENS = ("傻逼", "煞筆", "沙雕", "操你", "幹你", "去死", "廢物", "白痴", "白癡")


def _omit_from_model_context(text: str) -> bool:
    """Drop hostile lines so the next model call is not blocked with them."""
    compact = re.sub(r"[\s，。！？、,.!?\-—_「」\"']", "", text or "")
    return any(token in compact for token in _HOSTILE_CONTEXT_TOKENS)


def _guard_experimental_stage_reply(
    stage: str,
    student_text: str,
    visible: str,
) -> Optional[tuple[str, list[str], list[str]]]:
    """Replace a false pass. A normal model reply is left unchanged."""
    text = student_text or ""
    blob = visible or ""
    false_pass = ("方向是對的" in blob) or ("方向對了" in blob)
    if _omit_from_model_context(text) and (false_pass or _omit_from_model_context(blob)):
        return (
            "你有把想法寫出來，可是這個詞不太好。",
            ["我們先換成比較溫和的講法。"],
            ["故事裡是誰做了什麼？"],
        )
    stage_u = (stage or "").strip().upper()
    feeling = any(word in text for word in ("覺得", "心情", "難過", "開心", "生氣", "害怕"))
    story = any(word in text for word in ("爺爺", "阿松", "同學", "樹", "藏", "砍", "吃", "跑", "說", "他", "她"))
    if stage_u == "O" and false_pass and feeling and not story:
        return (
            "你寫到的是心情。",
            ["觀察段要寫故事裡的人做了什麼。"],
            ["是誰做了什麼事？"],
        )
    return None


def _draft_praise_line(text: str, stage: str) -> str:
    """稱讚要看得出有讀到原文（人／事／感受／行動片語），避免空泛句。"""
    raw = (text or "").strip()
    t = strip_orid_stage_tag(raw)
    s = (stage or "O").strip().upper()
    zh = _stage_name_zh_for_feedback(s)
    if not t:
        return "願意下筆就很棒，我們先寫一點點。"
    alt = personalized_control_praise_line(raw, zh)
    if alt:
        return alt
    one = raw.replace("\n", " ")
    for sep in ("。", "！", "？", "，"):
        if sep in one:
            one = one.split(sep, 1)[0].strip()
            break
    if len(one) > 36:
        one = one[:36] + "…"
    return f"你有寫到「{one}」，我有看到你正在寫「{zh}」這一段，方向是對的。"


def _control_feedback(stage: str, text: str) -> Tuple[bool, list[str], list[str], Optional[str], Optional[str]]:
    """
    無 LLM 時的規則回饋：只給一組「一個主點」的 missing + suggestion，加一句句型支架（example）。
    回傳：(ok, missing[:1], suggestions[:1], example_stem, praise)
    """
    raw = (text or "").strip()
    t = strip_orid_stage_tag(raw)
    s = (stage or "O").strip().upper()

    def _has_sentence() -> bool:
        return "。" in t or "！" in t or "？" in t

    stem = {
        "O": "你可以先寫：一開始……，後來……。先把事情照順序講出來就可以了。",
        "R": "你可以先寫：我覺得……，因為……。先寫感受，再補原因。",
        "I": "你可以先寫：這件事讓我明白……，因為……。先寫學到什麼，再補理由。",
        "D": "你可以先寫：下次遇到……，我會先……。先把你做得到的第一步寫出來。",
    }.get(s, "先寫一句你的想法，再補一個小細節。")

    if not t:
        return (
            False,
            ["這一段還沒有內容，我還看不出你的想法。"],
            ["現在只要先照著句型寫一句就好。"],
            stem,
            "願意下筆就很棒，我們先寫一點點。",
        )

    prior: list[tuple[str, str]] = []

    if s == "O":
        if student_o_meta_stuck(t):
            prior.append((CONTROL_O_META_MISSING, CONTROL_O_META_SUGGESTION))
        else:
            _feel = ("我覺得", "感到", "很溫暖", "很感人", "感動", "很好", "我喜歡", "讓人")
            _plot = (
                "把",
                "分給",
                "藏",
                "做",
                "最後",
                "然後",
                "一開始",
                "接著",
                "看到",
                "聽到",
                "做了",
                "主角",
                "同學",
                "爺",
                "柿",
            )
            if any(f in t for f in _feel) and not any(p in t for p in _plot) and len(t) < 55:
                prior.append(
                    (
                        "這段讀起來比較像在寫感覺；O 段我們先寫故事裡真的發生了什麼事。",
                        "你可以先寫「一開始誰做了什麼」，再補後來發生了什麼。",
                    )
                )
            elif len(t) < 12:
                prior.append(
                    (
                        "內容還有點短，你可以試著多寫一點；也可以先看看下方黃色區塊的句型，跟著接一句就好。",
                        "你可以先寫出故事裡「誰做了什麼」一句，再補「後來……」接下去。",
                    )
                )
            elif not _has_sentence():
                prior.append(
                    (
                        "讀起來還沒用一句話說完一件事",
                        "我們先把同一件事寫成完整一句，再用句號收尾，讓人知道先發生了什麼。",
                    )
                )
            elif len(t) < 25:
                prior.append(
                    ("事件順序還能再清楚一點", "你可以先寫前面發生什麼，再寫後來怎樣，順序會更清楚。")
                )
    elif s == "R":
        emo_kw = ["開心", "難過", "生氣", "害怕", "擔心", "緊張", "失望", "感動", "驚訝", "不公平", "高興", "難受"]
        if not any(k in t for k in emo_kw):
            prior.append(("還幾乎沒有寫到心情", "我們先寫一個明確感受，再補上是故事裡哪一幕讓你有這個感覺。"))
        elif "因為" not in t:
            prior.append(("還沒有寫「為什麼」會這樣想", "你可以把感受後面的原因接上去，讀的人才知道你為什麼會這樣想。"))
    elif s == "I":
        meaning = ["學到", "明白", "代表", "提醒", "意義", "價值", "道理", "重要"]
        if any(k in t for k in ["很難過", "很開心", "生氣", "害怕", "高興"]) and "因為" not in t and not any(
            k in t for k in meaning
        ) and len(t) < 40:
            prior.append(
                (
                    "這比較像寫感覺；I 段我們要寫你從故事裡明白或學到什麼。",
                    "你可以先寫你明白了什麼，再補故事裡哪個地方讓你有這個想法。",
                )
            )
        elif not any(
            k in t for k in ["我覺得", "提醒", "學到", "明白", "道理", "價值", "重要", "意義", "應該"]
        ):
            prior.append(("還沒有寫出你學到或明白什麼", "我們先把你學到的道理講出來，再補故事裡的理由。"))
        elif "因為" not in t and "所以" not in t:
            prior.append(("你想到的這個道理，還能加一個小理由", "你可以再補一句「為什麼會這樣想」，意思就會更完整。"))
    else:
        if any(w in t for w in ("更好的人", "變更好", "變成更好", "要更好", "變成好人", "變一個好")) and (
            "我會" not in t
        ) and len(t) < 45:
            prior.append(
                (
                    "這比較像心願；D 段我們要寫一個你下次做得到的小行動。",
                    "你可以把心願改成一個具體動作，寫出你下次遇到時第一步會怎麼做。",
                )
            )
        elif "我會" not in t and "下次" not in t:
            prior.append(("還沒有寫出要怎麼做", "我們先補一個你真的做得到的小動作，讓讀的人看到你下次會怎麼做。"))
        elif len(t) < 20:
            prior.append(
                (
                    "行動還可以更具體一點",
                    "你可以再寫清楚一點，例如什麼時候做、先做哪一步，行動就會更完整。",
                )
            )

    if prior:
        m0, s0 = prior[0]
        miss = [m0]
        sug = [s0]
        ok = False
        praise = _draft_praise_line(raw, s)
    else:
        miss = []
        sug = []
        ok = True
        praise = _draft_praise_line(raw, s)

    return ok, miss, sug, stem, praise


def _stage_name_zh_for_feedback(stage: str) -> str:
    s = (stage or "O").strip().upper()
    return {"O": "客觀", "R": "感受", "I": "意義", "D": "行動"}.get(s, "這一段")


class DActionAssessment(BaseModel):
    has_self_action: Optional[bool] = None
    action_is_concrete: Optional[bool] = None
    theme_aligned: Optional[bool] = None
    evidence_quote: Optional[str] = None
    missing_dimension: Optional[str] = None


class GenAIFeedbackOutput(BaseModel):
    ok: bool
    interaction_intent: str = "draft_attempt"
    student_reply: Optional[str] = None
    praise: Optional[str] = None
    missing: list[str] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list)
    example: Optional[str] = None
    improved: Optional[str] = None
    rubric_focus: Optional[str] = None
    rubric_level_estimate: Optional[Union[str, dict[str, Any]]] = None
    student_anchor_quote: Optional[str] = None
    draft_next_step: Optional[str] = None
    d_action_assessment: Optional[DActionAssessment] = None


def _normalize_feedback_list(value: Any, *, max_items: int = 3) -> list[str]:
    if isinstance(value, list):
        out: list[str] = []
        for x in value:
            s = str(x).strip()
            if s:
                out.append(s)
        return out[:max_items]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _rubric_meta_from_obj(obj: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    rf = obj.get("rubric_focus")
    rl = obj.get("rubric_level_estimate")
    if rf is not None and str(rf).strip():
        out["rubric_focus"] = str(rf).strip()
    if rl is not None:
        # Preserve dict (new multi-dimensional format) or non-empty string (legacy)
        if isinstance(rl, dict):
            out["rubric_level_estimate"] = rl
        elif str(rl).strip():
            out["rubric_level_estimate"] = str(rl).strip()
    for key in ("student_anchor_quote", "draft_next_step", "student_reply", "interaction_intent"):
        val = obj.get(key)
        if val is not None and str(val).strip():
            out[key] = str(val).strip()
    d_assessment = obj.get("d_action_assessment")
    if isinstance(d_assessment, dict):
        out["d_action_assessment"] = dict(d_assessment)
    return out


def _ensure_primary_rubric_level_fallback(
    *,
    stage: str,
    student_text: str,
    ok: bool,
    rubric_meta: dict[str, Any],
) -> dict[str, Any]:
    """Ensure first feedback round with content is not score-empty."""
    out = dict(rubric_meta or {})
    if not (student_text or "").strip():
        return out
    if primary_orid_level_from_rubric_meta(out, stage=stage) is not None:
        return out

    stage_u = (stage or "O").strip().upper()
    stage_to_primary = {"O": "O1", "R": "R1", "I": "I1", "D": "D1"}
    primary_id = stage_to_primary.get(stage_u, "O1")
    fallback_level = 3 if bool(ok) else 1
    fallback_label = "達標" if fallback_level >= 3 else "起步"

    out.setdefault("rubric_focus", primary_id)
    rl = out.get("rubric_level_estimate")
    if isinstance(rl, dict):
        if parse_level(rl.get(primary_id)) is None:
            rl[primary_id] = f"{fallback_level} {fallback_label}"
            out["rubric_level_estimate"] = rl
    else:
        out["rubric_level_estimate"] = {primary_id: f"{fallback_level} {fallback_label}"}
    out["rubric_level_fallback"] = True
    return out


def _apply_orid_rubric_ok_rule(
    ok: bool,
    rubric_meta: dict[str, Any],
    missing: list[str],
    *,
    stage: str = "O",
) -> bool:
    """
    V1.2 rule: ORID rubric is the only pass/fail source.
    Level 3/4 means pass unless book grounding already found a factual problem;
    level 1/2 means not pass. SEL guidance never changes this rule.
    """
    if _has_feedback_book_grounding_issue(missing):
        return False
    level = primary_orid_level_from_rubric_meta(rubric_meta, stage=stage)
    if level is None:
        rl_est = rubric_meta.get("rubric_level_estimate")
        if isinstance(rl_est, str) and rl_est.strip():
            level = parse_level(rl_est)
    if level is None:
        return bool(ok)
    if level in (1, 2):
        return False
    if level in (3, 4) and not _has_feedback_book_grounding_issue(missing):
        return True
    return bool(ok)


def _promote_rubric_level_for_softened_pass(
    rubric_meta: dict[str, Any] | None,
    *,
    stage: str,
) -> dict[str, Any]:
    """After B3 clears a false near-synonym miss, don't let a stale level-2 re-fail."""
    out = dict(rubric_meta or {})
    level = primary_orid_level_from_rubric_meta(out, stage=stage)
    if level is not None and level >= 3:
        return out
    stage_u = (stage or "O").strip().upper()
    stage_to_primary = {"O": "O1", "R": "R1", "I": "I1", "D": "D1"}
    primary_id = stage_to_primary.get(stage_u, "O1")
    out.setdefault("rubric_focus", primary_id)
    rl = out.get("rubric_level_estimate")
    if not isinstance(rl, dict):
        rl = {}
    else:
        rl = dict(rl)
    rl[primary_id] = "3 達標"
    out["rubric_level_estimate"] = rl
    out["softened_grounding_pass"] = True
    return out










def _d_level_three_requires_theme(book_pack: dict[str, Any] | None) -> bool:
    rubric = (book_pack or {}).get("writing_rubric") or {}
    items = (rubric.get("by_stage") or {}).get("D") or []
    for item in items:
        if not isinstance(item, dict) or str(item.get("id") or "") != "D1":
            continue
        levels = item.get("levels") or []
        if len(levels) < 3:
            return False
        level_three = levels[2]
        desc = str(level_three.get("desc") if isinstance(level_three, dict) else level_three)
        return "主題" in desc or "故事" in desc
    return False


def _enforce_d_theme_alignment(
    *,
    stage: str,
    student_text: str,
    book_pack: dict[str, Any] | None,
    ok: bool,
    missing: list[str],
    suggestions: list[str],
    example: Optional[str],
    rubric_meta: dict[str, Any],
    assessment_required: bool = False,
    keep_model_sentences: bool = False,
) -> tuple[bool, list[str], list[str], Optional[str], dict[str, Any]]:
    """Apply an explicit semantic theme check only when D1 level 3 requires it."""
    if (stage or "").strip().upper() != "D" or not _d_level_three_requires_theme(book_pack):
        return ok, missing, suggestions, example, rubric_meta

    assessment = (rubric_meta or {}).get("d_action_assessment")
    if not isinstance(assessment, dict):
        if not assessment_required:
            return ok, missing, suggestions, example, rubric_meta
        assessment = {
            "theme_aligned": False,
            "evidence_quote": (student_text or "").strip().rstrip("。！？")[:28],
            "missing_dimension": "off_theme",
        }
    if assessment.get("theme_aligned") is not False:
        return ok, missing, suggestions, example, rubric_meta

    out = dict(rubric_meta or {})
    levels = out.get("rubric_level_estimate")
    if isinstance(levels, dict):
        levels = dict(levels)
        levels["D1"] = "2 接近"
    else:
        levels = {"D1": "2 接近"}
    out["rubric_focus"] = "D1"
    out["rubric_level_estimate"] = levels
    out["d_theme_alignment_guard"] = True
    if "d_action_assessment" not in out:
        out["d_action_assessment_missing"] = True

    quote = str(assessment.get("evidence_quote") or "").strip()
    if not quote or quote not in (student_text or ""):
        quote = (student_text or "").strip().rstrip("。！？")[:28]
    title = str((book_pack or {}).get("book_title") or "這本書").strip()
    themes = [str(x).strip() for x in ((book_pack or {}).get("core_theme") or []) if str(x).strip()]
    theme_label = str((book_pack or {}).get("d_action_student_theme") or "").strip()
    theme_label = theme_label or "、".join(themes[:2]) or "這本書提醒你的事情"
    if keep_model_sentences:
        return False, missing, suggestions, example, out

    question = str((book_pack or {}).get("d_action_question") or "").strip()
    question = question or f"讀完《{title}》，你想主動做哪一件和{theme_label}有關的事？"
    new_missing = [f"你寫的「{quote}」是一個做得到的行動；但還沒有連到《{title}》提醒的「{theme_label}」。"]
    new_suggestions = [f"請回到 D 行動段，想一想：{question}"]
    return False, new_missing, new_suggestions, None, out




def _feedback_from_obj(
    *,
    stage: str,
    text: str,
    obj: dict[str, Any],
) -> Tuple[bool, list[str], list[str], Optional[str], Optional[str], Optional[str], dict[str, Any]]:
    ok = bool(obj.get("ok", False))
    missing = _normalize_feedback_list(obj.get("missing"), max_items=1)
    suggestions = _normalize_feedback_list(obj.get("suggestions"), max_items=1)

    pr_raw = obj.get("praise")
    praise = str(pr_raw).strip() if pr_raw else None

    example_raw = obj.get("example")
    improved_raw = obj.get("improved")

    example = str(example_raw).strip() if example_raw not in (None, "") else None
    improved = str(improved_raw).strip() if improved_raw not in (None, "") else None
    rubric_meta = _rubric_meta_from_obj(obj)

    if (not ok) and (not missing) and (not suggestions):
        stage_name = _stage_name_zh_for_feedback(stage)
        missing = [f"我還看不出{stage_name}這一段的兩個核心意思是否都已經說清楚。"]
        suggestions = ["請用自己的話再說清楚一個最重要的地方。"]
    if not praise:
        praise = None

    if improved and len(improved) > 120:
        improved = None

    if ok:
        # A passing rubric decision must not carry revision work. Otherwise the
        # UI says「完成」while still pressuring the student to copy a suggestion.
        missing = []
        suggestions = []
        example = None
        improved = None
        rubric_meta.pop("draft_next_step", None)
    else:
        suggestions = suggestions[:1]

    return ok, missing[:1], suggestions[:1], example, improved, praise, rubric_meta




def _format_revision_card_reply(
    *,
    praise: Optional[str],
    missing: list[str],
    suggestions: list[str],
) -> str:
    """Render semantic model output in the established three-card UI."""
    line1 = str(praise or "").strip() or "我有看到你正在試著把想法寫出來。"
    line2 = str(missing[0] if missing else "").strip() or "我們再把這段說清楚一點。"
    line3 = str(suggestions[0] if suggestions else "").strip() or "先想一個最重要的地方，再用自己的話補上一句。"
    return (
        f"你已經做到：\n{line1}\n\n"
        f"再想一想：\n{line2}\n\n"
        f"可以這樣修改：\n{line3}"
    )


def _remove_student_name_from_feedback(reply: str, display_name: Optional[str]) -> str:
    name = (display_name or "").strip()
    if not name:
        return reply
    return re.sub(rf"(?m)^{re.escape(name)}[，、,:：]\s*", "", reply)


def _prev_ai_opener_from_messages(msgs: list[Any]) -> Optional[str]:
    """Last message is treated as the current student turn; scan earlier AI texts."""
    if not msgs or len(msgs) < 2:
        return None
    for m in reversed(msgs[:-1]):
        if getattr(m, "sender", None) == "ai":
            t = (getattr(m, "text", None) or "").strip()
            if t:
                return t[:24]
    return None


async def _orid_feedback_internal_planner_o(
    *,
    stage: str,
    text: str,
    book_pack: Optional[dict[str, Any]],
    input_bucket: str,
    base_user_msg: str,
) -> str:
    """
    Optional Phase-B path: one unstructured call before structured JSON feedback.
    Gated by ORID_FEEDBACK_INTERNAL_PLANNER; O + meta-stuck + key_events only.
    """
    if not ORID_FEEDBACK_INTERNAL_PLANNER:
        return base_user_msg
    if (stage or "").strip().upper() != "O":
        return base_user_msg
    ke = (book_pack or {}).get("key_events")
    if not isinstance(ke, list) or not ke:
        return base_user_msg
    if not student_o_meta_stuck(text):
        return base_user_msg
    lines = [str(x).strip() for x in ke[:8] if str(x).strip()]
    if not lines:
        return base_user_msg
    ev_text = "\n".join(f"・{x}" for x in lines)
    planner_sys = (
        "你是內部教研備註助理；輸出只給下一個模型看，學生不會直接看到這段。"
        "用繁體中文，3～6 行短句：學生卡在哪、建議優先用哪一個書中事件當接寫錨、一句可照抄接寫的起頭。"
        "不要輸出 JSON，不要寫成整篇教學講稿。"
    )
    planner_user = (
        f"【input_bucket】{input_bucket}\n"
        f"【學生 O 段】\n{text.strip()}\n\n"
        f"【故事摘要關鍵事件】\n{ev_text}\n"
    )
    try:
        note = await _chat_completion(
            [
                {"role": "system", "content": planner_sys},
                {"role": "user", "content": planner_user},
            ],
            max_completion_tokens=400,
            temperature=None,
        )
    except Exception:
        logger.warning("ORID internal feedback planner (O) failed; continuing without note")
        return base_user_msg
    note = (note or "").strip()
    if not note:
        return base_user_msg
    return (
        "【內部分析備註（供你理解學生狀態；你仍必須只輸出規定的 JSON schema）】\n"
        f"{note}\n\n---\n\n"
        + base_user_msg
    )


async def _genai_feedback(
    *,
    stage: str,
    text: str,
    book_pack: Optional[dict[str, Any]],
    input_bucket: str = "normal",
    grounding_check: Optional[BookGroundingCheck] = None,
    rag_context: str = "",
    recent_context: str = "",
) -> Tuple[bool, list[str], list[str], Optional[str], Optional[str], Optional[str], dict[str, Any]]:
    rag_ctx = (rag_context or "").strip() or await get_feedback_rag_context(
        book_pack,
        text,
        stage=stage,
    )

    def _with_rag(
        result: Tuple[bool, list[str], list[str], Optional[str], Optional[str], Optional[str], dict[str, Any]],
    ) -> Tuple[bool, list[str], list[str], Optional[str], Optional[str], Optional[str], dict[str, Any]]:
        ok, miss, sug, ex, imp, praise, rubric = result
        if grounding_check is not None:
            rubric = {
                **(rubric or {}),
                "material_grounding_check": {
                    "status": grounding_check.status or (
                        "supported" if grounding_check.grounded is True else "legacy"
                    ),
                    "grounded": grounding_check.grounded,
                    "student_quote": grounding_check.unsupported_span or None,
                    "reason": grounding_check.reason or None,
                    "material_evidence": grounding_check.material_evidence or None,
                    "claims": grounding_check.claims,
                },
            }
        if rag_ctx:
            rubric = {**(rubric or {}), "rag_context": rag_ctx}
        return ok, miss, sug, ex, imp, praise, rubric

    sys, user_msg = build_genai_feedback_prompts(
        stage=stage,
        text=text,
        book_pack=book_pack,
        input_bucket=input_bucket,
        rag_context=rag_ctx,
        recent_context=recent_context,
    )
    user_msg = await _orid_feedback_internal_planner_o(
        stage=stage,
        text=text,
        book_pack=book_pack,
        input_bucket=input_bucket,
        base_user_msg=user_msg,
    )

    if client is None:
        return False, [], [], None, None, None, {"feedback_unavailable": True}

    kwargs = _openai_call_kwargs(
        messages=[
            {"role": "system", "content": sys},
            {"role": "user", "content": user_msg},
        ],
        response_format=GenAIFeedbackOutput,
    )
    kwargs["max_completion_tokens"] = ORID_FEEDBACK_MAX_COMPLETION_TOKENS
    if OPENAI_TEMPERATURE is not None:
        kwargs["temperature"] = OPENAI_TEMPERATURE

    structured_length_limited = False
    try:
        try:
            resp = await client.beta.chat.completions.parse(**kwargs)
        except BadRequestError as e:
            msg = str(e)
            if "temperature" in msg and ("unsupported" in msg or "Only the default" in msg):
                kwargs.pop("temperature", None)
                resp = await client.beta.chat.completions.parse(**kwargs)
            elif "max_completion_tokens" in msg and "unsupported" in msg:
                kwargs.pop("max_completion_tokens", None)
                resp = await client.beta.chat.completions.parse(**kwargs)
            elif "reasoning_effort" in msg and "unsupported" in msg:
                kwargs.pop("reasoning_effort", None)
                resp = await client.beta.chat.completions.parse(**kwargs)
            elif "response_format" in msg and "unsupported" in msg:
                kwargs.pop("response_format", None)
                raise
            else:
                raise

        parsed = resp.choices[0].message.parsed
        if parsed:
            if hasattr(parsed, "model_dump"):
                obj = parsed.model_dump()
            elif isinstance(parsed, dict):
                obj = parsed
            else:
                obj = getattr(parsed, "__dict__", {}) or {}
            return _with_rag(_feedback_from_obj(stage=stage, text=text, obj=obj))

    except Exception as e:
        logger.warning("writing feedback structured parse failed")
        msg = str(e)
        if "LengthFinishReasonError" in msg or "length limit was reached" in msg:
            structured_length_limited = True
            retry_kwargs = dict(kwargs)
            base_max = retry_kwargs.get("max_completion_tokens")
            try:
                base_val = int(base_max) if base_max is not None else 0
            except (TypeError, ValueError):
                base_val = 0
            retry_kwargs["max_completion_tokens"] = max(
                base_val,
                ORID_FEEDBACK_RETRY_MAX_COMPLETION_TOKENS,
            )
            try:
                resp2 = await client.beta.chat.completions.parse(**retry_kwargs)
                parsed2 = resp2.choices[0].message.parsed
                if parsed2:
                    if hasattr(parsed2, "model_dump"):
                        obj2 = parsed2.model_dump()
                    elif isinstance(parsed2, dict):
                        obj2 = parsed2
                    else:
                        obj2 = getattr(parsed2, "__dict__", {}) or {}
                    return _with_rag(_feedback_from_obj(stage=stage, text=text, obj=obj2))
            except Exception:
                logger.warning("writing feedback structured parse retry failed")

    try:
        manual_max = ORID_FEEDBACK_MAX_COMPLETION_TOKENS
        if structured_length_limited:
            base = int(manual_max) if manual_max is not None else 0
            manual_max = max(base, ORID_FEEDBACK_RETRY_MAX_COMPLETION_TOKENS)
        raw = await _chat_completion(
            [
                {"role": "system", "content": sys},
                {"role": "user", "content": user_msg},
            ],
            max_completion_tokens=manual_max,
            temperature=OPENAI_TEMPERATURE,
        )
        obj = extract_json_object(raw)
        if obj:
            return _with_rag(_feedback_from_obj(stage=stage, text=text, obj=obj))
    except Exception:
        logger.warning("writing feedback manual json parse failed")

    # The model did not return a usable reply. Do not invent a quality card.
    return False, [], [], None, None, None, {"feedback_unavailable": True}


def _ensure_orid_writing_v1(week: int) -> dict[str, Any]:
    return {
        "schema": "orid_writing_v1",
        "week": week,
        "stages": {
            "O": {"d1": "", "d2": ""},
            "R": {"d1": "", "d2": ""},
            "I": {"d1": "", "d2": ""},
            "D": {"d1": "", "d2": ""},
        },
    }


async def _maybe_advance_stage(
    db: AsyncSession,
    session_id: UUID,
    stage: str,
) -> bool:
    """
    After a feedback event is recorded, check if the student has accumulated
    enough ok=True passes in `stage` to advance current_stage to the next one.
    Does a fresh SELECT of OridSession to avoid reading an expired ORM object
    after a prior commit. Only advances if current_stage still equals `stage`
    (prevents double-advance from concurrent requests).
    Returns True if the stage was advanced.
    """
    required = get_required_pass(stage)
    try:
        # Fresh load — the OridSession object in the caller may be expired
        # after _try_dual_write_feedback's commit.
        sess_res = await db.execute(
            select(OridSession).where(OridSession.id == session_id)
        )
        live_session = sess_res.scalars().first()
        if not live_session:
            return False
        if (live_session.current_stage or "O").strip().upper() != stage.strip().upper():
            return False

        res = await db.execute(
            select(func.count(OridFeedbackEvent.id)).where(
                OridFeedbackEvent.session_id == session_id,
                OridFeedbackEvent.stage == stage,
                OridFeedbackEvent.ok == True,  # noqa: E712
            )
        )
        ok_count = int(res.scalar() or 0)
    except Exception:
        logger.warning("advance stage count failed")
        return False

    if ok_count >= required:
        new_stage = next_stage(stage)
        if new_stage != stage:
            live_session.current_stage = new_stage
            try:
                await db.commit()
                logger.info(
                    "stage advanced",
                    extra={
                        "session_id": str(session_id),
                        "from_stage": stage,
                        "to_stage": new_stage,
                        "ok_count": ok_count,
                        "required": required,
                    },
                )
                return True
            except Exception:
                logger.warning("advance stage commit failed")
                try:
                    await db.rollback()
                except Exception:
                    pass
    return False


async def _passed_feedback_stages(db: AsyncSession, session_id: UUID) -> set[str] | None:
    """Return stages with at least one persisted ok feedback in this session."""
    try:
        res = await db.execute(
            select(OridFeedbackEvent.stage)
            .where(
                OridFeedbackEvent.session_id == session_id,
                OridFeedbackEvent.ok == True,  # noqa: E712
            )
            .distinct()
        )
        return {
            str(stage or "").strip().upper()
            for stage in res.scalars().all()
            if str(stage or "").strip().upper() in {"O", "R", "I", "D"}
        }
    except Exception:
        logger.warning("passed feedback stages query failed", exc_info=True)
        return None


async def _try_dual_write_feedback(
    db: AsyncSession,
    *,
    session_id: UUID,
    user_id: UUID,
    stage: str,
    draft: str,
    student_text: str,
    feedback_strength: Optional[str],
    condition: str,
    source: str,
    ok: bool,
    praise: Optional[str],
    missing: list[str],
    suggestions: list[str],
    example: Optional[str],
) -> None:
    """
    Dual-write: record attempt snapshot + structured feedback into analytics tables.
    Wrapped in try/except — never raises, never blocks the main API response.
    """
    try:
        compact = re.sub(r"\s+", "", student_text or "")
        attempt = OridStageAttempt(
            session_id=session_id,
            user_id=user_id,
            stage=stage,
            draft=draft,
            student_text=student_text or "",
            word_count=len(compact),
            feedback_strength=feedback_strength,
            condition=condition,
            source=source,
        )
        db.add(attempt)
        await db.flush()

        event = OridFeedbackEvent(
            attempt_id=attempt.id,
            session_id=session_id,
            user_id=user_id,
            stage=stage,
            draft=draft,
            ok=ok,
            praise=praise,
            missing_json=json.dumps(missing, ensure_ascii=False),
            suggestions_json=json.dumps(suggestions, ensure_ascii=False),
            example=example,
        )
        db.add(event)
        await db.commit()
    except Exception:
        logger.warning("dual write feedback failed")
        try:
            await db.rollback()
        except Exception:
            pass


# ----------------------------
# Routes
# ----------------------------
@router.get("/me/capabilities", response_model=OridMeCapabilitiesRead)
async def orid_me_capabilities(user: User = Depends(current_active_user)):
    login = getattr(user, "email", None)
    return OridMeCapabilitiesRead(
        orid_can_force_new=_user_can_force_new(user),
        unlocked_formal_weeks=unlocked_formal_weeks_for_login(login),
    )


@router.post("/readings", response_model=ReadingRead)
async def create_reading(
    data: ReadingCreate,
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    _require_teacher_or_admin(user)
    reading = Reading(**data.model_dump())
    db.add(reading)
    await db.commit()
    await db.refresh(reading)
    return reading


@router.get("/readings/{reading_id}", response_model=ReadingRead)
async def get_reading(
    reading_id: UUID,
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    r = await db.execute(select(Reading).filter(Reading.id == reading_id))
    reading = r.scalars().first()
    if not reading:
        raise HTTPException(status_code=404, detail="Reading not found")
    return reading


@router.post("/sessions", response_model=OridSessionRead)
async def create_session(
    data: OridSessionCreate,
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    _reject_student_flow_for_teacher(user)
    r = await db.execute(select(Reading).filter(Reading.id == data.reading_id))
    reading = r.scalars().first()
    if not reading:
        raise HTTPException(status_code=404, detail="Reading not found")

    wk = _week_from_reading_title(reading.title)
    bu = book_unit_from_week(wk) if wk is not None else None

    # Students cannot self-assign condition; only force_new-capable accounts may override.
    if data.condition and _user_can_force_new(user):
        sess_condition = normalize_orid_condition(data.condition, default=DEFAULT_ORID_CONDITION)
    else:
        sess_condition = session_condition_from_user_orid_condition(
            getattr(user, "orid_condition", None)
        )

    s = OridSession(
        user_id=user.id,
        reading_id=data.reading_id,
        condition=sess_condition,
        current_stage="O",
        stage_turn=0,
        thread_id=None,
        book_unit=bu,
    )
    db.add(s)
    await db.commit()
    await db.refresh(s)
    await seed_writing_coach_welcome_if_needed(db, session=s, reading=reading)
    return s


@router.post("/sessions/ensure", response_model=OridSessionRead)
async def ensure_session(
    week: int = Query(..., ge=0, le=TOTAL_WEEKS),
    condition: Optional[str] = Query(default=None),
    force_new: bool = Query(False, description="true 時強制建立新 session；false 取最近一次（同書單元）。"),
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    _reject_student_flow_for_teacher(user)
    _assert_student_week_allowed(week, user)
    title = DEFAULT_READING_TITLE_TEMPLATE.format(week=week)
    bu = book_unit_from_week(week)
    user_email = getattr(user, "email", None)

    # Determine the effective condition for this user:
    # admin/test override via URL ?condition=, else map User.orid_condition → session condition.
    def _resolve_condition(url_override: Optional[str]) -> str:
        if url_override and _user_can_force_new(user):
            return normalize_orid_condition(url_override, default=DEFAULT_ORID_CONDITION)
        return session_condition_from_user_orid_condition(getattr(user, "orid_condition", None))

    def _session_stale(sess: OridSession) -> bool:
        """True if the user's condition changed after this session was created."""
        from datetime import timezone

        updated_at = getattr(user, "orid_condition_updated_at", None)
        if updated_at is None:
            return False
        sess_created = getattr(sess, "created_at", None)
        if sess_created is None:
            return False
        if sess_created.tzinfo is None:
            sess_created = sess_created.replace(tzinfo=timezone.utc)
        if updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=timezone.utc)
        return sess_created < updated_at

    if force_new:
        if not _user_can_force_new(user):
            raise HTTPException(status_code=403, detail="force_new 未授權")
        reading = await _get_or_create_reading_for_week(db, week)
        new_condition = _resolve_condition(condition)
        new_session = OridSession(
            user_id=user.id,
            reading_id=reading.id,
            condition=new_condition,
            current_stage="O",
            stage_turn=0,
            thread_id=None,
            book_unit=bu,
        )
        db.add(new_session)
        await db.commit()
        await db.refresh(new_session)
        await seed_writing_coach_welcome_if_needed(db, session=new_session, reading=reading)
        return new_session

    # 同書單元：沿用最近且未因組別變更而過期的 session
    s_stmt = (
        select(OridSession)
        .where(OridSession.user_id == user.id, OridSession.book_unit == bu)
        .order_by(OridSession.created_at.desc())
        .limit(8)
    )
    s_res = await db.execute(s_stmt)
    session = next((s for s in s_res.scalars().all() if not _session_stale(s)), None)

    reading = await _get_or_create_reading_for_week(db, week)

    if session:
        session.reading_id = reading.id
        await db.commit()
        await db.refresh(session)
        await seed_writing_coach_welcome_if_needed(db, session=session, reading=reading)
        return session

    # 舊資料：依當週 reading title 找的 session（無 book_unit）
    legacy_stmt = (
        select(OridSession)
        .join(Reading, OridSession.reading_id == Reading.id)
        .where(OridSession.user_id == user.id, Reading.title == title)
        .order_by(OridSession.created_at.desc())
        .limit(8)
    )
    s2 = await db.execute(legacy_stmt)
    legacy_session = next((s for s in s2.scalars().all() if not _session_stale(s)), None)
    if legacy_session:
        legacy_session.book_unit = bu
        legacy_session.reading_id = reading.id
        await db.commit()
        await db.refresh(legacy_session)
        await seed_writing_coach_welcome_if_needed(db, session=legacy_session, reading=reading)
        return legacy_session

    # Create new session (either no existing session, or existing session is stale due to condition change)
    new_condition = _resolve_condition(condition)
    new_session = OridSession(
        user_id=user.id,
        reading_id=reading.id,
        condition=new_condition,
        current_stage="O",
        stage_turn=0,
        thread_id=None,
        book_unit=bu,
    )
    db.add(new_session)
    await db.commit()
    await db.refresh(new_session)
    await seed_writing_coach_welcome_if_needed(db, session=new_session, reading=reading)
    return new_session


@router.get("/progress", response_model=OridProgressRead)
async def get_orid_progress(
    session_id: UUID = Query(...),
    week: int = Query(..., ge=0, le=TOTAL_WEEKS),
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    """Return persisted badges for the student's session/week."""
    _assert_student_week_allowed(week, user)
    r = await db.execute(select(OridSession).filter(OridSession.id == session_id))
    session = r.scalars().first()
    if not session or session.user_id != user.id:
        raise HTTPException(status_code=404, detail="Session not found")

    writing_content = await _fetch_latest_writing_content_for_week(
        db, user.id, session.id, week
    )
    progress = await load_session_progress(
        db,
        user_id=user.id,
        session_id=session.id,
        week=week,
        writing_content=writing_content,
        empty_writing_factory=_ensure_orid_writing_v1,
    )
    return OridProgressRead(**progress)


async def _used_help_this_week(db: AsyncSession, *, user_id: UUID, session_id: UUID, week: int) -> bool:
    res = await db.execute(
        select(OridWeeklyResearchSummary.guide_use_count).where(
            OridWeeklyResearchSummary.user_id == user_id,
            OridWeeklyResearchSummary.session_id == session_id,
            OridWeeklyResearchSummary.week == week,
        )
    )
    return int(res.scalar() or 0) > 0


async def _record_encouragement_badges(
    db: AsyncSession,
    *,
    user: User,
    session: OridSession,
    week: int,
    writing_obj: dict[str, Any] | None,
    used_help: bool,
    live_text: str = "",
) -> tuple[list[str], list[str]]:
    """Award encouragement badges. Already-earned badges stay earned."""
    current = [
        badge_id
        for badge_id in encouragement_badges_from_writing(
            writing_obj,
            week=week,
            used_help=used_help,
            live_text=live_text,
        )
        if badge_id in badge_ids_available_for_week(week, encouragement=True)
    ]
    prev = await get_earned_badges_from_db(db, user_id=user.id, session_id=session.id, week=week)
    new_badges = get_new_badges(prev, current)
    if new_badges:
        await record_badge_events(
            db,
            user_id=user.id,
            session_id=session.id,
            reading_id=session.reading_id,
            week=week,
            task_type=task_type_for_week(week),
            condition=session.condition,
            new_badge_ids=new_badges,
            word_count=len((live_text or "").strip()),
            feedback_count=0,
            prompt_view_count=0,
            used_feedback_or_prompt=used_help,
        )
    await sync_badges(
        db,
        user_id=user.id,
        week=week,
        session_id=session.id,
        badge_count=len(set(prev + current)),
    )
    return list(set(prev + current)), new_badges


@router.post("/prompt-usage", response_model=PromptUsageResponse)
async def record_prompt_usage(
    data: PromptUsageRequest,
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    _reject_student_flow_for_teacher(user)
    """Count a guide use and award encouragement badges. No quality score."""
    week = int(data.week)
    _assert_student_week_allowed(week, user)
    r = await db.execute(select(OridSession).filter(OridSession.id == data.session_id))
    session = r.scalars().first()
    if not session or session.user_id != user.id:
        raise HTTPException(status_code=404, detail="Session not found")

    existing_stmt = select(func.coalesce(func.sum(OridBadgeEvent.prompt_view_count), 0)).where(
        OridBadgeEvent.user_id == user.id,
        OridBadgeEvent.session_id == session.id,
        OridBadgeEvent.week == week,
    )
    existing_count_res = await db.execute(existing_stmt)
    existing_prompt_views = int(existing_count_res.scalar() or 0)
    new_prompt_total = existing_prompt_views + data.prompt_view_count

    await bump_guide_use(db, user_id=user.id, week=week, session_id=session.id, amount=data.prompt_view_count)
    raw = await _fetch_latest_writing_content_for_week(db, user.id, session.id, week)
    writing_obj = (
        ensure_orid_writing_obj(raw_content=raw, week=week, empty_factory=_ensure_orid_writing_v1)
        if raw
        else None
    )
    if is_control_condition(session.condition, default=DEFAULT_ORID_CONDITION):
        earned, new_badges = await _record_encouragement_badges(
            db,
            user=user,
            session=session,
            week=week,
            writing_obj=writing_obj,
            used_help=await _used_help_this_week(
                db, user_id=user.id, session_id=session.id, week=week
            ),
        )
    else:
        earned = await get_earned_badges_from_db(
            db, user_id=user.id, session_id=session.id, week=week
        )
        new_badges = []
    await db.commit()

    return PromptUsageResponse(
        prompt_view_count=new_prompt_total,
        earnedBadges=earned,
        newlyEarnedBadges=new_badges,
    )


async def _persist_control_check_writing(
    db: AsyncSession,
    *,
    user: User,
    session: OridSession,
    week: int,
    stage: str,
    text: str,
    ok: bool,
    levels: dict[str, int] | None,
) -> dict[str, Any]:
    """Store the check result on this week's writing without counting a save."""
    raw = await _fetch_latest_writing_content_for_week(db, user.id, session.id, week)
    obj = ensure_orid_writing_obj(
        raw_content=raw,
        week=week,
        empty_factory=_ensure_orid_writing_v1,
    )
    if stage == "ALL":
        obj["synthesis_draft"] = text
        obj["week2_flow"] = "synthesis"
        if levels:
            obj["synthesis_rubric_levels"] = levels
    else:
        upsert_feedback_into_stage(
            obj=obj,
            stage=stage,
            draft="d1",
            text=text,
            ok=ok,
            missing=[],
            suggestions=[],
            example=None,
            improved=None,
            empty_factory=_ensure_orid_writing_v1,
        )
    if session.reading_id is None:
        return obj
    content_str = json.dumps(obj, ensure_ascii=False)
    ins = pg_insert(OridWeekSubmission).values(
        id=uuid4(),
        user_id=user.id,
        reading_id=session.reading_id,
        session_id=session.id,
        week=week,
        content=content_str,
    )
    ins = ins.on_conflict_do_update(
        constraint="uq_orid_week_submissions_user_session_week",
        set_={
            "content": ins.excluded.content,
            "updated_at": func.now(),
        },
    )
    await db.execute(ins)
    return obj


_CHECK_UNAVAILABLE = "檢查失敗，請再按一次。"


async def _judge_stage_like_experimental(
    *,
    stage: str,
    text: str,
    book_pack: Optional[dict[str, Any]],
) -> bool:
    """Same pass rule as the experimental group. Student-facing sentences are discarded."""
    if client is None:
        raise HTTPException(status_code=503, detail=_CHECK_UNAVAILABLE)
    input_bucket = classify_student_input(text)
    grounding_check: Optional[BookGroundingCheck] = None
    if stage in ("O", "R", "I") and not skip_book_grounding_enforcement(
        input_bucket, student_text=text, book_pack=book_pack
    ):
        grounding_check = await _llm_book_grounding_check(
            student_text=text,
            stage=stage,
            book_pack=book_pack,
        )
    ok, missing, suggestions, example, _improved, _praise, rubric = await _genai_feedback(
        stage=stage,
        text=text,
        book_pack=book_pack,
        input_bucket=input_bucket,
        grounding_check=grounding_check,
    )
    if not rubric:
        raise HTTPException(status_code=503, detail=_CHECK_UNAVAILABLE)
    ok, missing, suggestions = await _enforce_feedback_book_grounding(
        text,
        book_pack,
        stage,
        bool(ok),
        missing,
        suggestions,
        use_llm_checker=True,
        input_bucket=input_bucket,
        grounding_check=grounding_check,
    )
    prior_missing = list(missing or [])
    ok, missing, suggestions = soften_overstrict_grounding_feedback(
        text,
        book_pack,
        stage,
        bool(ok),
        missing,
        suggestions,
    )
    if ok and not missing and prior_missing:
        rubric = _promote_rubric_level_for_softened_pass(rubric, stage=stage)
    rubric = _ensure_primary_rubric_level_fallback(
        stage=stage,
        student_text=text,
        ok=bool(ok),
        rubric_meta=rubric,
    )
    ok = _apply_orid_rubric_ok_rule(bool(ok), rubric, missing, stage=stage)
    ok, missing, suggestions, _example, rubric = _enforce_d_theme_alignment(
        stage=stage,
        student_text=text,
        book_pack=book_pack,
        ok=bool(ok),
        missing=missing,
        suggestions=suggestions,
        example=example,
        rubric_meta=rubric,
        assessment_required=True,
        keep_model_sentences=True,
    )
    ok, _missing, _suggestions, _rubric = experimental_action_override(
        stage=stage,
        student_text=text,
        book_pack=book_pack,
        ok=bool(ok),
        missing=missing,
        suggestions=suggestions,
        rubric_meta=rubric,
        keep_model_sentences=True,
    )
    return bool(ok)


async def _judge_synthesis_like_experimental(
    db: AsyncSession,
    *,
    user: User,
    session: OridSession,
    week: int,
    text: str,
    book_pack: Optional[dict[str, Any]],
) -> dict[str, int]:
    """Same four synthesis levels as the experimental group. The written reply is discarded."""
    if client is None:
        raise HTTPException(status_code=503, detail=_CHECK_UNAVAILABLE)
    prior_weeks = prior_orid_weeks_for_synthesis(week)
    slots = await _orid_stage_slots_from_weeks(db, user.id, session.id, prior_weeks)
    grounding_check: Optional[BookGroundingCheck] = None
    try:
        grounding_check = await _llm_book_grounding_check(
            student_text=text,
            stage="ALL",
            book_pack=book_pack,
        )
    except Exception:
        logger.warning("control synthesis grounding failed")
    mismatch_quote = ""
    if (
        grounding_check is not None
        and grounding_check.grounded is False
        and grounding_check.status == "contradicted"
    ):
        mismatch_quote = align_grounding_span(text, grounding_check.unsupported_span)
    if not mismatch_quote:
        canonical_pack = BOOK_PACK_BY_WEEK.get(prior_weeks[-1])
        mismatch_quote = first_concrete_mismatch_sentence(
            text, book_pack, canonical_pack if isinstance(canonical_pack, dict) else None
        )
    mismatch_quote = clear_synthesis_mismatch_quote_if_book_supported(
        mismatch_quote, text, book_pack
    )
    system_prompt = build_synthesis_coach_system_prompt(
        book_context=build_synthesis_book_context(book_pack),
        week1_orid_lines=slots,
        source_weeks=prior_weeks,
        student_display_name=(getattr(user, "display_name", None) or "").strip() or None,
        student_login=(getattr(user, "email", None) or "").strip() or None,
        student_text=text,
        material_mismatch_quote=mismatch_quote,
    )
    try:
        raw = await _chat_completion(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": text},
            ],
            max_completion_tokens=max(700, OPENAI_MAX_COMPLETION_TOKENS),
            temperature=(
                OPENAI_TEMPERATURE
                if OPENAI_TEMPERATURE is not None
                else ORID_MAIN_FALLBACK_TEMPERATURE
            ),
            response_format={"type": "json_object"},
        )
        parsed = extract_json_object(raw)
    except HTTPException:
        raise
    except Exception:
        logger.warning("control synthesis judge failed")
        raise HTTPException(status_code=503, detail=_CHECK_UNAVAILABLE) from None
    levels = cap_synthesis_action_level(
        normalize_synthesis_levels(parsed.get("rubric_levels")),
        text,
        book_pack,
    )
    if len(levels) != len(SYNTHESIS_CRITERIA_ORDER):
        raise HTTPException(status_code=503, detail=_CHECK_UNAVAILABLE)
    if mismatch_quote:
        levels["content_integration"] = min(int(levels.get("content_integration", 2)), 2)
    levels = cap_synthesis_levels_for_essay(levels, text, book_pack)
    return levels


@router.post("/control-check", response_model=ControlCheckResponse)
async def control_check(
    data: ControlCheckRequest,
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    _reject_student_flow_for_teacher(user)
    """Control group: same rubric as experimental, checklist only. No hint text."""
    r = await db.execute(select(OridSession).filter(OridSession.id == data.session_id))
    session = r.scalars().first()
    if not session or session.user_id != user.id:
        raise HTTPException(status_code=404, detail="Session not found")
    if not is_control_condition(session.condition, default=DEFAULT_ORID_CONDITION):
        raise HTTPException(status_code=403, detail="這個檢查只給控制組使用。")

    week = data.week
    _assert_student_week_allowed(week, user)

    stage = (data.stage or "O").strip().upper()
    text = (data.student_text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="請先寫一些內容再檢查。")
    if _is_meta_or_injection_text(text):
        raise HTTPException(status_code=400, detail="請直接寫你的作文內容。")

    rr = await db.execute(select(Reading).filter(Reading.id == session.reading_id))
    reading = rr.scalars().first()
    book_pack = load_book_pack_from_reading(reading) or canonical_book_pack_for_week(week)

    if is_synthesis_week(week):
        if stage != "ALL":
            raise HTTPException(status_code=400, detail="整合寫作請檢查整篇。")
        levels = await _judge_synthesis_like_experimental(
            db,
            user=user,
            session=session,
            week=week,
            text=text,
            book_pack=book_pack,
        )
        checks = silent_synthesis_checks(levels)
        ok = all(item.passed for item in checks)
        reply = "這篇可以了。" if ok else ""
    else:
        if stage not in writable_stages(week):
            raise HTTPException(status_code=400, detail="這一週不能檢查這一段。")
        ok = await _judge_stage_like_experimental(stage=stage, text=text, book_pack=book_pack)
        checks = silent_stage_checks(stage, ok)
        levels = None
        reply = "這段可以了。" if ok else ""

    obj = await _persist_control_check_writing(
        db,
        user=user,
        session=session,
        week=week,
        stage=stage,
        text=text,
        ok=ok,
        levels=levels,
    )

    earned, new_badges = await _record_encouragement_badges(
        db,
        user=user,
        session=session,
        week=week,
        writing_obj=obj,
        used_help=await _used_help_this_week(db, user_id=user.id, session_id=session.id, week=week),
        live_text=text,
    )
    await db.commit()

    return ControlCheckResponse(
        ok=ok,
        reply=reply,
        stage=stage,
        checks=[{"label": item.label, "passed": item.passed} for item in checks],
        earnedBadges=earned,
        newlyEarnedBadges=new_badges,
        synthesis_rubric_levels=levels,
    )


@router.post("/writing-coach/chat", response_model=WritingCoachChatResponse)
async def writing_coach_chat(
    data: WritingCoachChatRequest,
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    _reject_student_flow_for_teacher(user)
    _assert_student_week_allowed(int(data.week), user)
    request_started = time.perf_counter()
    timings_ms: dict[str, int] = {}

    def mark_timing(name: str, started: float) -> None:
        timings_ms[name] = round((time.perf_counter() - started) * 1000)

    async def timed_call(name: str, operation: Any) -> Any:
        started = time.perf_counter()
        try:
            return await operation
        finally:
            mark_timing(name, started)

    setup_started = time.perf_counter()
    r = await db.execute(select(OridSession).filter(OridSession.id == data.session_id))
    session = r.scalars().first()
    if not session or session.user_id != user.id:
        raise HTTPException(status_code=404, detail="Session not found")

    condition = normalize_orid_condition(session.condition, default=DEFAULT_ORID_CONDITION)
    # Control: fixed guide pages only — block all personalized coach / feedback paths.
    if is_control_condition(condition, default=DEFAULT_ORID_CONDITION):
        raise HTTPException(status_code=403, detail=CONTROL_AI_FORBIDDEN_DETAIL)

    rr = await db.execute(select(Reading).filter(Reading.id == session.reading_id))
    reading = rr.scalars().first()
    book_pack = load_book_pack_from_reading(reading)
    mark_timing("setup", setup_started)

    stage_in = (data.stage or "O").strip().upper()
    draft_key = (data.draft or "d1").strip().lower()
    if draft_key not in ("d1", "d2"):
        draft_key = "d1"
    source = (data.source or "free_text").strip().lower()
    body = (data.student_text or "").strip()

    fb_rubric: dict[str, Any] = {}

    if source == "synthesis_feedback":
        if stage_in != "ALL":
            raise HTTPException(status_code=400, detail="synthesis_feedback requires stage ALL")
        stage_ctx = "ALL"
    else:
        stage_ctx = stage_in if stage_in in ("O", "R", "I", "D") else "O"

    if source == "feedback_button" and not body:
        raise HTTPException(status_code=400, detail="student_text is empty for feedback_button")

    if source == "synthesis_feedback" and not body:
        raise HTTPException(status_code=400, detail="student_text is empty")

    if source not in ("feedback_button", "synthesis_feedback") and not body:
        raise HTTPException(status_code=400, detail="student_text is empty")

    if body and _is_meta_or_injection_text(body):
        raise HTTPException(
            status_code=400,
            detail="這段內容看起來像是在要求系統忽略規則，請直接描述你的想法或作文內容。",
        )

    input_bucket = classify_student_input(body) if body else classify_student_input("")
    if not await _allow_chat_message(db, user.id):
        msg = "請慢一點，我們一次說一個重點。"
        db.add(OridChatMessage(session_id=session.id, stage=stage_ctx, sender="ai", text=msg))
        await db.commit()
        return WritingCoachChatResponse(
            session_id=session.id,
            ai_reply=msg,
            stage=stage_ctx,
            meta={"rate_limited": True},
        )

    display_student = body

    db.add(OridChatMessage(session_id=session.id, stage=stage_ctx, sender="student", text=display_student))
    await db.commit()

    msgs = await _load_recent_session_messages(
        db,
        session.id,
        limit=max(ORID_HISTORY_LIMIT + 12, 24),
    )
    recent_feedback_context = "\n".join(
        f"{'學生' if getattr(message, 'sender', '') == 'student' else '教練'}："
        f"{str(getattr(message, 'text', '') or '').strip()[:500]}"
        for message in msgs[:-1][-4:]
        if str(getattr(message, "text", "") or "").strip()
        and not _omit_from_model_context(str(getattr(message, "text", "") or ""))
    )

    coach_turn_seed = f"{user.id}:{session.id}:{len(msgs)}"
    opening_hint = pick_variant(coach_turn_seed, input_bucket)
    prev_ai_opener = _prev_ai_opener_from_messages(msgs)
    display_nm = (getattr(user, "display_name", None) or "").strip() or None
    login_id = (getattr(user, "email", None) or "").strip() or None

    condition = normalize_orid_condition(session.condition, default=DEFAULT_ORID_CONDITION)
    fb_ok: Optional[bool] = None
    fb_missing: list[str] = []
    fb_sug: list[str] = []
    fb_ex: Optional[str] = None
    fb_imp: Optional[str] = None
    fb_praise: Optional[str] = None
    coach_meta: dict[str, Any] = {}
    synthesis_levels: dict[str, int] = {}
    synthesis_focus: str | None = None
    synthesis_sel_focus: str | None = None
    feedback_strength = detect_feedback_strength(stage_ctx, body) if source == "feedback_button" else None

    if source == "feedback_button":
        anchor_line = book_anchor_one_line(book_pack)
        fb_rubric: dict[str, Any] = {}
        genai_path = not is_control_condition(condition, default=DEFAULT_ORID_CONDITION)
        grounding_check: Optional[BookGroundingCheck] = None
        if (
            genai_path
            and client is not None
            and stage_ctx.strip().upper() in ("O", "R", "I")
            and not skip_book_grounding_enforcement(input_bucket, student_text=body, book_pack=book_pack)
        ):
            grounding_started = time.perf_counter()
            grounding_check = await _llm_book_grounding_check(
                student_text=body,
                stage=stage_ctx,
                book_pack=book_pack,
            )
            mark_timing("book_grounding", grounding_started)
        if not genai_path:
            fb_ok, fb_missing, fb_sug, fb_ex, fb_praise = _control_feedback(stage_ctx, body)
            fb_imp = None
            if (
                stage_ctx.strip().upper() == "O"
                and (anchor_line or "").strip()
                and is_o_placeholder_or_stuck_draft(body)
            ):
                fb_ex = None
        else:
            evaluation_started = time.perf_counter()
            fb_ok, fb_missing, fb_sug, fb_ex, fb_imp, fb_praise, fb_rubric = await _genai_feedback(
                stage=stage_ctx,
                text=body,
                book_pack=book_pack,
                input_bucket=input_bucket,
                grounding_check=grounding_check,
                recent_context=recent_feedback_context,
            )
            mark_timing("feedback_evaluation", evaluation_started)

        feedback_unavailable = bool((fb_rubric or {}).get("feedback_unavailable"))
        if not feedback_unavailable:
            fb_ok, fb_missing, fb_sug = await _enforce_feedback_book_grounding(
                body,
            book_pack,
            stage_ctx,
            bool(fb_ok),
            fb_missing,
            fb_sug,
            use_llm_checker=genai_path,
            input_bucket=input_bucket,
            grounding_check=grounding_check,
        )
        if genai_path and not feedback_unavailable:
            prior_missing = list(fb_missing or [])
            fb_ok, fb_missing, fb_sug = soften_overstrict_grounding_feedback(
                body,
                book_pack,
                stage_ctx,
                bool(fb_ok),
                fb_missing,
                fb_sug,
            )
            if fb_ok and not fb_missing and prior_missing:
                fb_rubric = _promote_rubric_level_for_softened_pass(
                    fb_rubric, stage=stage_ctx
                )
        if grounding_check is not None:
            coach_meta["material_grounded"] = grounding_check.grounded
            coach_meta["material_grounding_status"] = grounding_check.status
            coach_meta["material_grounding_span"] = grounding_check.unsupported_span

        fb_rubric = _ensure_primary_rubric_level_fallback(
            stage=stage_ctx,
            student_text=body,
            ok=bool(fb_ok),
            rubric_meta=fb_rubric,
        )
        fb_ok = _apply_orid_rubric_ok_rule(bool(fb_ok), fb_rubric, fb_missing, stage=stage_ctx)
        fb_ok, fb_missing, fb_sug, fb_ex, fb_rubric = _enforce_d_theme_alignment(
            stage=stage_ctx,
            student_text=body,
            book_pack=book_pack,
            ok=bool(fb_ok),
            missing=fb_missing,
            suggestions=fb_sug,
            example=fb_ex,
            rubric_meta=fb_rubric,
            assessment_required=bool(genai_path and client is not None),
            keep_model_sentences=bool(genai_path),
        )
        if genai_path:
            fb_ok, fb_missing, fb_sug, fb_rubric = experimental_action_override(
                stage=stage_ctx,
                student_text=body,
                book_pack=book_pack,
                ok=bool(fb_ok),
                missing=fb_missing,
                suggestions=fb_sug,
                rubric_meta=fb_rubric,
                keep_model_sentences=True,
            )

        coach_meta["interaction_intent"] = str(
            fb_rubric.get("interaction_intent") or "draft_attempt"
        )
        if genai_path and not feedback_unavailable:
            guarded = _guard_experimental_stage_reply(
                stage_ctx,
                body,
                "\n".join([str(fb_praise or ""), *[str(item) for item in fb_missing], *[str(item) for item in fb_sug]]),
            )
            if guarded is not None:
                fb_ok = False
                fb_praise, fb_missing, fb_sug = guarded

        # ── Experimental-group completion path (genai, fb_ok=True) ──────────
        # Hard constraint: only runs when genai_path is True.
        # Control-group paths MUST NOT enter here.
        if feedback_unavailable:
            fb_ok = False
            ai_reply = "我這次沒有看完，請再按一次取得回饋。"
            coach_meta["feedback_unavailable"] = True
            coach_meta["student_feedback_kind"] = "retry"
        elif genai_path and fb_ok:
            # 1) Persist full research snapshot BEFORE clearing student-facing fields
            research_snapshot: dict[str, Any] = {
                "missing": list(fb_missing),
                "suggestions": list(fb_sug),
                "example": fb_ex,
                "improved": fb_imp,
                "rubric_focus": fb_rubric.get("rubric_focus"),
                "rubric_level_estimate": fb_rubric.get("rubric_level_estimate"),
                "student_anchor_quote": fb_rubric.get("student_anchor_quote"),
                "draft_next_step": fb_rubric.get("draft_next_step"),
                "d_action_assessment": fb_rubric.get("d_action_assessment"),
            }
            await _try_dual_write_feedback(
                db,
                session_id=session.id,
                user_id=user.id,
                stage=stage_ctx,
                draft=draft_key,
                student_text=body,
                feedback_strength=feedback_strength,
                condition=condition,
                source=source,
                ok=True,
                praise=fb_praise,
                missing=fb_missing,
                suggestions=fb_sug,
                example=fb_ex,
            )
            await _maybe_advance_stage(db, session.id, stage_ctx)
            # 2) Clear student-facing modification fields
            fb_missing = []
            fb_sug = []
            fb_ex = None
            fb_imp = None
            # 3) Store research data in coach_meta
            coach_meta["student_feedback_kind"] = "complete"
            coach_meta["research_feedback"] = research_snapshot
            completed_stages = await _passed_feedback_stages(db, session.id)
            ai_reply = format_genai_completed_feedback_reply(
                stage=stage_ctx,
                praise=fb_praise,
                completed_stages=completed_stages,
                completion_note=str(fb_rubric.get("student_reply") or "").strip() or None,
            )

        # ── Control group or no-client fallback ─────────────────────────────
        elif is_control_condition(condition, default=DEFAULT_ORID_CONDITION) or client is None:
            ai_reply = format_control_feedback_reply(
                ok=bool(fb_ok),
                missing=fb_missing,
                suggestions=fb_sug,
                stage=stage_ctx,
                book_anchor=anchor_line,
                example=fb_ex,
                praise=fb_praise,
                student_draft=body,
            )
            await _try_dual_write_feedback(
                db,
                session_id=session.id,
                user_id=user.id,
                stage=stage_ctx,
                draft=draft_key,
                student_text=body,
                feedback_strength=feedback_strength,
                condition=condition,
                source=source,
                ok=bool(fb_ok),
                praise=fb_praise,
                missing=fb_missing,
                suggestions=fb_sug,
                example=fb_ex,
            )
            if fb_ok:
                await _maybe_advance_stage(db, session.id, stage_ctx)

        # ── Experimental-group revision path (genai, fb_ok=False) ───────────
        else:
            # The evaluator decides the content; this layer only restores the
            # established three-card presentation without re-judging semantics.
            fb_missing = fb_missing[:1]
            fb_sug = fb_sug[:1]
            ai_reply = _format_revision_card_reply(
                praise=fb_praise,
                missing=fb_missing,
                suggestions=fb_sug,
            )
            await _try_dual_write_feedback(
                db,
                session_id=session.id,
                user_id=user.id,
                stage=stage_ctx,
                draft=draft_key,
                student_text=body,
                feedback_strength=feedback_strength,
                condition=condition,
                source=source,
                ok=bool(fb_ok),
                praise=fb_praise,
                missing=fb_missing,
                suggestions=fb_sug,
                example=fb_ex,
            )
            # fb_ok is False in this branch; _maybe_advance_stage not called
    elif source == "synthesis_feedback":
        prior_orid_weeks = prior_orid_weeks_for_synthesis(int(data.week or 1))
        prior_orid_week = prior_orid_weeks[-1]
        prior_orid_slots = await _orid_stage_slots_from_weeks(
            db, user.id, session.id, prior_orid_weeks
        )
        syn_phase = getattr(data, "synthesis_phase", None)
        syn_round = int(getattr(data, "feedback_round", None) or 1)
        if syn_round not in (1, 2):
            syn_round = 1
        reading_ex = getattr(data, "reading_excerpt", None)
        syn_clarify = bool(getattr(data, "synthesis_clarify", False))
        # The book checker runs first so its finding can be handed to the model
        # as input. Only the student's own sentence is passed, not the answer.
        synthesis_grounding_check: Optional[BookGroundingCheck] = None
        try:
            synthesis_grounding_check = await timed_call(
                "book_grounding",
                _llm_book_grounding_check(
                    student_text=body,
                    stage="ALL",
                    book_pack=book_pack,
                ),
            )
        except Exception as grounding_error:
            logger.warning("synthesis book grounding failed: %s", grounding_error)
            synthesis_grounding_check = None
        mismatch_quote = ""
        if (
            synthesis_grounding_check is not None
            and synthesis_grounding_check.grounded is False
            and synthesis_grounding_check.status == "contradicted"
        ):
            mismatch_quote = align_grounding_span(
                body, synthesis_grounding_check.unsupported_span
            )
        if not mismatch_quote:
            canonical_pack = BOOK_PACK_BY_WEEK.get(prior_orid_week)
            mismatch_quote = first_concrete_mismatch_sentence(
                body, book_pack, canonical_pack if isinstance(canonical_pack, dict) else None
            )
        # Drop false "not in book" quotes when the span is actually supported
        # by story excerpts / near-synonyms (verbatim paste was being denied).
        mismatch_quote = clear_synthesis_mismatch_quote_if_book_supported(
            mismatch_quote, body, book_pack
        )
        # Synthesis needs the whole book, including the ending. The old caps
        # stopped before the Zhu closing lines and caused false mismatches.
        book_context = build_synthesis_book_context(book_pack)
        sys_p = build_synthesis_coach_system_prompt(
            book_context=book_context,
            week1_orid_lines=prior_orid_slots,
            source_weeks=prior_orid_weeks,
            student_display_name=display_nm,
            student_login=login_id,
            opening_hint=opening_hint,
            prev_ai_opener=prev_ai_opener,
            synthesis_phase=syn_phase,
            feedback_round=syn_round,
            reading_excerpt=reading_ex,
            synthesis_clarify=syn_clarify,
            student_text=body,
            material_mismatch_quote=mismatch_quote,
        )
        hist_syn: list[dict[str, str]] = []
        for m in msgs[-ORID_HISTORY_LIMIT:]:
            role = "user" if m.sender == "student" else "assistant"
            hist_syn.append({"role": role, "content": str(m.text or "")})
        oa_syn: list[dict[str, str]] = [{"role": "system", "content": sys_p}]
        oa_syn.extend(hist_syn)
        try:
            raw_synthesis = await timed_call(
                "synthesis_evaluation",
                _chat_completion(
                    oa_syn,
                    max_completion_tokens=max(700, OPENAI_MAX_COMPLETION_TOKENS),
                    temperature=(
                        OPENAI_TEMPERATURE
                        if OPENAI_TEMPERATURE is not None
                        else ORID_MAIN_FALLBACK_TEMPERATURE
                    ),
                    response_format={"type": "json_object"},
                ),
            )
            parsed_synthesis = extract_json_object(raw_synthesis)
            synthesis_levels = cap_synthesis_action_level(
                normalize_synthesis_levels(parsed_synthesis.get("rubric_levels")),
                body,
                book_pack,
            )
            ai_reply = str(parsed_synthesis.get("reply") or "").strip()
            if len(synthesis_levels) == len(SYNTHESIS_CRITERIA_ORDER):
                gap = first_synthesis_gap(synthesis_levels)
                requested_focus = str(parsed_synthesis.get("focus") or "").strip()
                focus_is_valid = (
                    requested_focus
                    if requested_focus in SYNTHESIS_CRITERIA_ORDER
                    and synthesis_levels.get(requested_focus, 0) < 3
                    else None
                )
                synthesis_focus = focus_is_valid or gap
                requested_sel = str(parsed_synthesis.get("sel_focus") or "").strip().upper()
                synthesis_sel_focus = (
                    requested_sel
                    if requested_sel in {"SEL_SA", "SEL_SM", "SEL_SOA", "SEL_RS", "SEL_RD"}
                    else None
                )
            else:
                synthesis_focus = "content_integration"
            ai_reply = synthesis_visible_reply(ai_reply, synthesis_focus)
        except Exception:
            ai_reply = "我這邊有點忙不過來，你先儲存草稿，等一下再試試看。"
        if mismatch_quote:
            synthesis_focus = "content_integration"
            if synthesis_levels:
                synthesis_levels["content_integration"] = min(
                    int(synthesis_levels.get("content_integration", 2)),
                    2,
                )
            ai_reply = ensure_synthesis_mismatch_reply(ai_reply, mismatch_quote)
        if synthesis_levels:
            synthesis_levels = cap_synthesis_levels_for_essay(
                synthesis_levels, body, book_pack
            )
            synthesis_focus = first_synthesis_gap(synthesis_levels) or synthesis_focus
            if synthesis_focus and all(
                int(synthesis_levels.get(key) or 0) >= 3 for key in SYNTHESIS_CRITERIA_ORDER
            ):
                synthesis_focus = None
        previous_draft = previous_synthesis_student_text(msgs, body)
        if not essay_support_present(body, book_pack):
            synthesis_focus = first_synthesis_gap(synthesis_levels) or "content_integration"
            ai_reply = KEEP_ESSAY_REPLY
        elif essay_lost_support(previous_draft, body, book_pack):
            synthesis_focus = synthesis_focus or "content_integration"
            ai_reply = KEEP_ESSAY_REPLY
        if synthesis_levels:
            ai_reply = align_synthesis_reply_with_levels(
                ai_reply, synthesis_levels, synthesis_focus
            )
        ai_reply = drop_false_synthesis_mismatch_reply(
            ai_reply, body, book_pack, synthesis_focus
        )
        if synthesis_grounding_check is not None:
            coach_meta["synthesis_material_grounded"] = synthesis_grounding_check.grounded
            coach_meta["synthesis_grounding_status"] = synthesis_grounding_check.status
            coach_meta["synthesis_grounding_span"] = synthesis_grounding_check.unsupported_span
        if not (ai_reply or "").strip():
            ai_reply = "我有看到你的整合草稿，你可以再說一下最想調整的是銜接、具體例子，還是心得的深度？"
        coach_meta["synthesis_context"] = True
        coach_meta["synthesis_phase"] = syn_phase
        coach_meta["feedback_round"] = syn_round
        if synthesis_levels:
            coach_meta["synthesis_rubric_levels"] = synthesis_levels
            coach_meta["synthesis_focus"] = synthesis_focus
            coach_meta["synthesis_sel_focus"] = synthesis_sel_focus
            coach_meta["synthesis_complete"] = all(
                synthesis_levels.get(key, 0) >= 3 for key in SYNTHESIS_CRITERIA_ORDER
            )
        if reading_ex:
            coach_meta["reading_excerpt_injected"] = True
        await bump_guide_use(db, user_id=user.id, week=data.week, session_id=session.id, amount=1)
    else:
        if is_control_condition(condition, default=DEFAULT_ORID_CONDITION):
            ai_reply = format_control_free_text_reply(stage_ctx)
        else:
            book_context = build_book_context_block(book_pack)
            sys_p = build_writing_coach_system_prompt(
                stage=stage_ctx,
                book_context=book_context,
                source=source,
                student_display_name=display_nm,
                student_login=login_id,
                input_bucket=input_bucket,
                opening_hint=opening_hint,
                prev_ai_opener=prev_ai_opener,
            )
            hist: list[dict[str, str]] = []
            for m in msgs[-ORID_HISTORY_LIMIT:]:
                role = "user" if m.sender == "student" else "assistant"
                hist.append({"role": role, "content": str(m.text or "")})
            oa_messages: list[dict[str, str]] = [{"role": "system", "content": sys_p}]
            oa_messages.extend(hist)
            try:
                ai_reply = await _chat_completion(
                    oa_messages,
                    max_completion_tokens=OPENAI_MAX_COMPLETION_TOKENS,
                    temperature=OPENAI_TEMPERATURE if OPENAI_TEMPERATURE is not None else ORID_MAIN_FALLBACK_TEMPERATURE,
                )
            except Exception:
                ai_reply = "我這邊有點忙不過來，你先儲存草稿，等一下再試試看。"
            if not (ai_reply or "").strip():
                ai_reply = "我有看到你的訊息，你可以再具體說一下想改哪一句嗎？"

    ai_reply = strip_markdown_for_student_chat((ai_reply or "").strip())
    if source == "feedback_button" and display_nm:
        ai_reply = _remove_student_name_from_feedback(ai_reply, display_nm)

    db.add(OridChatMessage(session_id=session.id, stage=stage_ctx, sender="ai", text=ai_reply))
    await db.commit()

    # ---- Rubric progress + badge computation (must not fail the chat reply) ----
    progress_started = time.perf_counter()
    badge_meta: dict[str, Any] = {}
    if source == "feedback_button":
        # Research summary: "取得回饋" was used regardless of ok/not-ok outcome
        # below — counts as one guiding-resource use for the experimental group.
        # Committed independently so it persists even if scoring/badges below fail.
        await bump_guide_use(db, user_id=user.id, week=data.week, session_id=session.id, amount=1)
        await db.commit()
        try:
            # Academic week 1–7 (not book_unit). Badge events + writing lookup must match
            # OridWeekSubmission.week / research summary week keys.
            try:
                week_num = int(data.week)
            except (ValueError, TypeError):
                week_num = 1
            if not is_valid_week(week_num):
                week_num = 1

            orid_levels: dict[str, Any] = {}
            sel_levels: dict[str, Any] = {}
            saved_raw: Optional[str] = None
            saved_obj: Optional[dict[str, Any]] = None
            try:
                saved_raw = await _fetch_latest_writing_content_for_week(
                    db, user.id, session.id, week_num
                )
                if saved_raw:
                    saved_obj = ensure_orid_writing_obj(
                        raw_content=saved_raw,
                        week=week_num,
                        empty_factory=_ensure_orid_writing_v1,
                    )
                    orid_levels, sel_levels = collect_levels_from_writing_obj(saved_obj)
            except Exception:
                logger.warning("collect saved rubric levels failed", exc_info=True)

            rubric_level_estimate = (fb_rubric or {}).get("rubric_level_estimate")
            rubric_focus = (fb_rubric or {}).get("rubric_focus")
            if (fb_rubric or {}).get("feedback_unavailable"):
                rubric_level_estimate = None
            if rubric_level_estimate is not None and (
                isinstance(rubric_level_estimate, dict) or str(rubric_level_estimate).strip()
            ):
                apply_single_level_estimate(
                    stage=stage_ctx,
                    rubric_focus=rubric_focus,
                    rubric_level_estimate=rubric_level_estimate,
                    orid_levels=orid_levels,
                    sel_levels=sel_levels,
                )
            if is_control_condition(condition, default=DEFAULT_ORID_CONDITION):
                earned, new_badges = await _record_encouragement_badges(
                    db,
                    user=user,
                    session=session,
                    week=week_num,
                    writing_obj=saved_obj,
                    used_help=True,
                    live_text=body or "",
                )
                try:
                    await db.commit()
                except Exception:
                    logger.exception(
                        "badge persistence failed",
                        extra={"session_id": str(session.id)},
                    )
                badge_meta = {
                    "earnedBadges": earned,
                    "newlyEarnedBadges": new_badges,
                }
            else:
                has_content = bool((body or "").strip())
                stage_u = (stage_ctx or "O").strip().upper()
                stages_passed: set[str] = set()
                try:
                    writings_by_week = await _load_reference_writing_objs(
                        db, user.id, session.id, week_num
                    )
                    writings_by_week[week_num] = saved_obj
                    stages_passed = _stages_passed_across_weeks(writings_by_week, mode="ok")
                except Exception:
                    logger.warning("stages_passed_from_writing_obj failed", exc_info=True)
                this_week_stages = set(writable_stages(week_num))
                stages_passed |= stages_passed_from_orid_levels(orid_levels) & this_week_stages
                if fb_ok and stage_u in this_week_stages:
                    stages_passed.add(stage_u)
                prev_badges = await get_earned_badges_from_db(
                    db, user_id=user.id, session_id=session.id, week=week_num
                )
                current_badges = [
                    b
                    for b in calculate_earned_badges(
                        has_writing_content=has_content,
                        has_used_feedback_or_prompt=True,
                        stages_passed=stages_passed,
                    )
                    if b in badge_ids_available_for_week(week_num)
                ]
                new_badges = get_new_badges(prev_badges, current_badges)
                try:
                    if new_badges:
                        await record_badge_events(
                            db,
                            user_id=user.id,
                            session_id=session.id,
                            reading_id=session.reading_id,
                            week=week_num,
                            task_type="orid_stage",
                            condition=condition,
                            new_badge_ids=new_badges,
                            word_count=len(body) if body else 0,
                            feedback_count=1,
                            prompt_view_count=0,
                            used_feedback_or_prompt=True,
                        )
                    await sync_badges(
                        db,
                        user_id=user.id,
                        week=week_num,
                        session_id=session.id,
                        badge_count=len(set(prev_badges + current_badges)),
                    )
                    await db.commit()
                except Exception:
                    logger.exception(
                        "badge persistence failed",
                        extra={"session_id": str(session.id)},
                    )
                badge_meta = {
                    "earnedBadges": list(set(prev_badges + current_badges)),
                    "newlyEarnedBadges": new_badges,
                }

        except Exception:
            logger.exception(
                "feedback progress/badge block failed; returning chat reply without badge meta",
                extra={"session_id": str(session.id), "stage": stage_ctx},
            )
            badge_meta = {}
    elif source == "synthesis_feedback":
        # One independent badge per integrated-writing criterion at level 3+.
        try:
            try:
                week_num = int(data.week)
            except (ValueError, TypeError):
                week_num = 1
            if not is_valid_week(week_num):
                week_num = 1

            saved_raw = await _fetch_latest_writing_content_for_week(
                db, user.id, session.id, week_num
            )
            saved_obj = (
                ensure_orid_writing_obj(
                    raw_content=saved_raw,
                    week=week_num,
                    empty_factory=_ensure_orid_writing_v1,
                )
                if saved_raw
                else None
            )
            if is_control_condition(condition, default=DEFAULT_ORID_CONDITION):
                earned, new_badges = await _record_encouragement_badges(
                    db,
                    user=user,
                    session=session,
                    week=week_num,
                    writing_obj=saved_obj,
                    used_help=True,
                    live_text=body or "",
                )
                await db.commit()
                badge_meta = {
                    "earnedBadges": earned,
                    "newlyEarnedBadges": new_badges,
                }
            else:
                prev_badges = await get_earned_badges_from_db(
                    db, user_id=user.id, session_id=session.id, week=week_num
                )
                current_synth_badges = [
                    b
                    for b in calculate_earned_synthesis_badges(rubric_levels=synthesis_levels)
                    if b in badge_ids_available_for_week(week_num)
                ]
                previous_draft = previous_synthesis_student_text(msgs, body or "")
                if withhold_new_synthesis_badges(body or "", previous_draft, book_pack):
                    current_synth_badges = [b for b in current_synth_badges if b in prev_badges]
                new_synth_badges = get_new_badges(prev_badges, current_synth_badges)
                if new_synth_badges:
                    await record_badge_events(
                        db,
                        user_id=user.id,
                        session_id=session.id,
                        reading_id=session.reading_id,
                        week=week_num,
                        task_type="synthesis",
                        condition=condition,
                        new_badge_ids=new_synth_badges,
                        word_count=len(body) if body else 0,
                        feedback_count=1,
                        prompt_view_count=0,
                        used_feedback_or_prompt=True,
                    )
                await sync_badges(
                    db,
                    user_id=user.id,
                    week=week_num,
                    session_id=session.id,
                    badge_count=len(set(prev_badges + current_synth_badges)),
                )
                await db.commit()
                badge_meta = {
                    "earnedBadges": list(set(prev_badges + current_synth_badges)),
                    "newlyEarnedBadges": new_synth_badges,
                }
        except Exception:
            logger.exception(
                "synthesis badge block failed; returning chat reply without badge meta",
                extra={"session_id": str(session.id)},
            )
            badge_meta = {}

    mark_timing("progress_and_badges", progress_started)
    timings_ms["total"] = round((time.perf_counter() - request_started) * 1000)
    coach_meta.update(
        {
            "condition": condition,
            "source": source,
            "draft": draft_key,
            "feedback_strength": feedback_strength,
            "input_bucket": input_bucket,
            "opening_hint": opening_hint,
            "timings_ms": timings_ms,
            **({"rubric_focus": rf} if (rf := (fb_rubric.get("rubric_focus") if source == "feedback_button" else None)) else {}),
            **({"rubric_level_estimate": rl} if (rl := (fb_rubric.get("rubric_level_estimate") if source == "feedback_button" else None)) else {}),
            **badge_meta,
        }
    )
    logger.info(
        "writing_coach_chat latency session=%s stage=%s source=%s condition=%s total_ms=%s timings=%s",
        session.id,
        stage_ctx,
        source,
        condition,
        timings_ms["total"],
        json.dumps(timings_ms, ensure_ascii=False, sort_keys=True),
    )
    return WritingCoachChatResponse(
        session_id=session.id,
        ai_reply=ai_reply,
        stage=stage_ctx,
        feedback_ok=fb_ok,
        feedback_praise=fb_praise,
        feedback_missing=fb_missing,
        feedback_suggestions=fb_sug,
        feedback_example=fb_ex,
        feedback_improved=fb_imp,
        meta=coach_meta,
    )


@router.post("/writings/assist", response_model=WritingAssistResponse)
async def writing_assist(
    data: WritingAssistRequest,
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    _reject_student_flow_for_teacher(user)
    _assert_student_week_allowed(int(data.week), user)
    r = await db.execute(select(OridSession).filter(OridSession.id == data.session_id))
    session = r.scalars().first()
    if not session or session.user_id != user.id:
        raise HTTPException(status_code=404, detail="Session not found")

    if is_control_condition(session.condition, default=DEFAULT_ORID_CONDITION):
        raise HTTPException(status_code=403, detail=CONTROL_AI_FORBIDDEN_DETAIL)

    rr = await db.execute(select(Reading).filter(Reading.id == session.reading_id))
    reading = rr.scalars().first()
    book_pack = load_book_pack_from_reading(reading)

    msgs = await _load_recent_session_messages(db, session.id, limit=24)

    if (data.context_draft or "").strip():
        stage_history = [f"學生目前在此段的草稿：\n{(data.context_draft or '').strip()[:1500]}"]
    else:
        stage_history = _recent_session_lines(msgs, limit=12)
        if not stage_history:
            stage_history = ["(尚無回饋對話，請學生先寫幾句或與寫作教練聊聊)"]

    return await llm_generate_writing(
        stage=data.stage,
        draft=data.draft,
        book_pack=book_pack,
        chat_history=stage_history,
        base_text=data.base_text,
    )


@router.post("/writings/feedback", response_model=WritingFeedbackResponse)
async def writing_feedback(
    data: WritingFeedbackRequest,
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    _reject_student_flow_for_teacher(user)
    _assert_student_week_allowed(int(data.week), user)
    r = await db.execute(select(OridSession).filter(OridSession.id == data.session_id))
    session = r.scalars().first()
    if not session or session.user_id != user.id:
        raise HTTPException(status_code=404, detail="Session not found")

    if is_control_condition(session.condition, default=DEFAULT_ORID_CONDITION):
        raise HTTPException(status_code=403, detail=CONTROL_AI_FORBIDDEN_DETAIL)

    rr = await db.execute(select(Reading).filter(Reading.id == session.reading_id))
    reading = rr.scalars().first()
    book_pack = load_book_pack_from_reading(reading)

    text = (data.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="text is empty")

    condition = normalize_orid_condition(session.condition, default=DEFAULT_ORID_CONDITION)
    feedback_strength = detect_feedback_strength(data.stage, text)
    wf_input_bucket = classify_student_input(text)

    praise: Optional[str] = None
    rubric_snap: dict[str, Any] = {}
    genai_path = not is_control_condition(condition, default=DEFAULT_ORID_CONDITION)
    grounding_check: Optional[BookGroundingCheck] = None
    if (
        genai_path
        and client is not None
        and (data.stage or "O").strip().upper() in ("O", "R", "I")
        and not skip_book_grounding_enforcement(wf_input_bucket, student_text=text, book_pack=book_pack)
    ):
        grounding_check = await _llm_book_grounding_check(
            student_text=text,
            stage=data.stage,
            book_pack=book_pack,
        )
    if not genai_path:
        ok, missing, suggestions, _, praise = _control_feedback(data.stage, text)
        example = None
        improved = None
    else:
        ok, missing, suggestions, example, improved, praise, rubric_snap = await _genai_feedback(
            stage=data.stage,
            text=text,
            book_pack=book_pack,
            input_bucket=wf_input_bucket,
            grounding_check=grounding_check,
        )

    ok, missing, suggestions = await _enforce_feedback_book_grounding(
        text,
        book_pack,
        data.stage,
        bool(ok),
        missing,
        suggestions,
        use_llm_checker=genai_path,
        input_bucket=wf_input_bucket,
        grounding_check=grounding_check,
    )
    if genai_path:
        prior_missing = list(missing or [])
        ok, missing, suggestions = soften_overstrict_grounding_feedback(
            text,
            book_pack,
            data.stage,
            bool(ok),
            missing,
            suggestions,
        )
        if ok and not missing and prior_missing:
            rubric_snap = _promote_rubric_level_for_softened_pass(
                rubric_snap, stage=data.stage
            )
    if grounding_check is not None:
        rubric_snap["material_grounded"] = grounding_check.grounded
        rubric_snap["material_grounding_status"] = grounding_check.status
        rubric_snap["material_grounding_span"] = grounding_check.unsupported_span
    rubric_snap = _ensure_primary_rubric_level_fallback(
        stage=data.stage,
        student_text=text,
        ok=bool(ok),
        rubric_meta=rubric_snap,
    )
    ok = _apply_orid_rubric_ok_rule(bool(ok), rubric_snap, missing, stage=data.stage)
    ok, missing, suggestions, example, rubric_snap = _enforce_d_theme_alignment(
        stage=data.stage,
        student_text=text,
        book_pack=book_pack,
        ok=bool(ok),
        missing=missing,
        suggestions=suggestions,
        example=example,
        rubric_meta=rubric_snap,
        assessment_required=bool(genai_path and client is not None),
        keep_model_sentences=bool(genai_path),
    )
    if genai_path:
        ok, missing, suggestions, rubric_snap = experimental_action_override(
            stage=data.stage,
            student_text=text,
            book_pack=book_pack,
            ok=bool(ok),
            missing=missing,
            suggestions=suggestions,
            rubric_meta=rubric_snap,
            keep_model_sentences=True,
        )
    wf_meta: dict[str, Any] = {
        "condition": condition,
        "feedback_strength": feedback_strength,
        **rubric_snap,
        "model": OPENAI_MODEL,
        "max_completion_tokens": OPENAI_MAX_COMPLETION_TOKENS,
        "saved_to_writing_id": None,
        "prompts_ok": PROMPTS_OK,
        "prompts_import_error": PROMPTS_IMPORT_ERROR,
        "openai_enabled": OPENAI_ENABLED,
        "checker_ok": CHECKER_OK,
        "checker_import_error": CHECKER_IMPORT_ERROR,
    }

    # ── Experimental-group completion path (genai, ok=True) ─────────────────
    if genai_path and ok:
        wf_research: dict[str, Any] = {
            "missing": list(missing),
            "suggestions": list(suggestions),
            "example": example,
            "improved": improved,
            "rubric_focus": rubric_snap.get("rubric_focus"),
            "rubric_level_estimate": rubric_snap.get("rubric_level_estimate"),
            "student_anchor_quote": rubric_snap.get("student_anchor_quote"),
            "draft_next_step": rubric_snap.get("draft_next_step"),
            "d_action_assessment": rubric_snap.get("d_action_assessment"),
        }
        await _try_dual_write_feedback(
            db,
            session_id=session.id,
            user_id=user.id,
            stage=data.stage,
            draft=data.draft,
            student_text=text,
            feedback_strength=feedback_strength,
            condition=condition,
            source="writing_feedback_api",
            ok=True,
            praise=praise,
            missing=missing,
            suggestions=suggestions,
            example=example,
        )
        await _maybe_advance_stage(db, session.id, data.stage)
        missing = []
        suggestions = []
        example = None
        improved = None
        wf_meta["student_feedback_kind"] = "complete"
        wf_meta["research_feedback"] = wf_research
    else:
        # Trim to single missing / single next step for revision
        missing = missing[:1]
        suggestions = suggestions[:1]
        await _try_dual_write_feedback(
            db,
            session_id=session.id,
            user_id=user.id,
            stage=data.stage,
            draft=data.draft,
            student_text=text,
            feedback_strength=feedback_strength,
            condition=condition,
            source="writing_feedback_api",
            ok=ok,
            praise=praise,
            missing=missing,
            suggestions=suggestions,
            example=example,
        )
        if ok:
            await _maybe_advance_stage(db, session.id, data.stage)

    return WritingFeedbackResponse(
        stage=data.stage,
        draft=data.draft,
        ok=ok,
        praise=praise,
        missing=missing,
        suggestions=suggestions,
        example=example,
        improved=improved,
        meta=wf_meta,
    )


@router.post("/writings", response_model=OridWritingRead)
async def create_writing(
    data: OridWritingCreate,
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    _reject_student_flow_for_teacher(user)
    r = await db.execute(select(OridSession).filter(OridSession.id == data.session_id))
    session = r.scalars().first()
    if not session or session.user_id != user.id:
        raise HTTPException(status_code=404, detail="Session not found")

    rr = await db.execute(select(Reading).filter(Reading.id == data.reading_id))
    reading = rr.scalars().first()
    if not reading:
        raise HTTPException(status_code=404, detail="Reading not found")

    if session.reading_id != data.reading_id:
        raise HTTPException(status_code=400, detail="reading_id does not match session.reading_id")

    _assert_student_week_allowed(int(data.week), user)

    if not data.content.strip():
        raise HTTPException(status_code=400, detail="content is empty")

    content_str = _strip_system_score_from_writing_content(data.content.strip())

    ins = pg_insert(OridWeekSubmission).values(
        id=uuid4(),
        user_id=user.id,
        reading_id=data.reading_id,
        session_id=data.session_id,
        week=data.week,
        content=content_str,
    )
    ins = ins.on_conflict_do_update(
        constraint="uq_orid_week_submissions_user_session_week",
        set_={
            "content": ins.excluded.content,
            "reading_id": ins.excluded.reading_id,
            "updated_at": func.now(),
        },
    ).returning(OridWeekSubmission)

    res = await db.execute(ins)
    w = res.scalar_one()

    writing_obj = ensure_orid_writing_obj(
        raw_content=content_str,
        week=data.week,
        empty_factory=_ensure_orid_writing_v1,
    )
    if data.save_intent == "autosave":
        await sync_autosave_word_count(
            db,
            user_id=user.id,
            week=data.week,
            session_id=data.session_id,
            writing_obj=writing_obj,
        )
    else:
        await bump_save_and_maybe_revision(
            db,
            user_id=user.id,
            week=data.week,
            session_id=data.session_id,
            writing_obj=writing_obj,
        )
    if data.save_intent == "submit":
        await mark_submitted(db, user_id=user.id, week=data.week, session_id=data.session_id)

    if is_control_condition(session.condition, default=DEFAULT_ORID_CONDITION):
        await _record_encouragement_badges(
            db,
            user=user,
            session=session,
            week=data.week,
            writing_obj=writing_obj,
            used_help=await _used_help_this_week(
                db, user_id=user.id, session_id=session.id, week=data.week
            ),
        )

    await db.commit()
    return w


@router.get("/writings", response_model=list[OridWritingRead])
async def list_writings(
    session_id: Optional[UUID] = Query(default=None),
    reading_id: Optional[UUID] = Query(default=None),
    week: Optional[int] = Query(default=None),
    latest: bool = Query(default=False),
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    q = select(OridWeekSubmission).filter(OridWeekSubmission.user_id == user.id)

    if session_id:
        q = q.filter(OridWeekSubmission.session_id == session_id)
    if reading_id:
        q = q.filter(OridWeekSubmission.reading_id == reading_id)
    if week:
        q = q.filter(OridWeekSubmission.week == week)

    q = q.order_by(OridWeekSubmission.created_at.desc())
    if latest:
        q = q.limit(1)

    r = await db.execute(q)
    return r.scalars().all()


@router.put("/writings/{writing_id}", response_model=OridWritingRead)
async def update_writing(
    writing_id: UUID,
    data: OridWritingUpdate,
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    _reject_student_flow_for_teacher(user)
    r = await db.execute(
        select(OridWeekSubmission).filter(
            OridWeekSubmission.id == writing_id,
            OridWeekSubmission.user_id == user.id,
        )
    )
    w = r.scalars().first()
    if not w:
        raise HTTPException(status_code=404, detail="Writing not found")

    content = (data.content or "").strip()
    if not content:
        raise HTTPException(status_code=400, detail="content is empty")

    content = _strip_system_score_from_writing_content(content)

    w.content = content
    await db.commit()
    await db.refresh(w)
    return w


@router.get("/messages", response_model=list[OridMessageRead])
async def list_messages(
    session_id: UUID = Query(...),
    order: str = Query("asc", pattern="^(asc|desc)$"),
    limit: int = Query(200, ge=1, le=1000),
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    r = await db.execute(select(OridSession).filter(OridSession.id == session_id))
    session = r.scalars().first()
    if not session or session.user_id != user.id:
        raise HTTPException(status_code=404, detail="Session not found")

    reading = None
    if session.reading_id:
        r_reading = await db.execute(select(Reading).filter(Reading.id == session.reading_id))
        reading = r_reading.scalars().first()
    await seed_writing_coach_welcome_if_needed(db, session=session, reading=reading)

    q = select(OridChatMessage).filter(OridChatMessage.session_id == session_id)
    q = q.order_by(OridChatMessage.created_at.asc() if order == "asc" else OridChatMessage.created_at.desc())
    q = q.limit(limit)

    res = await db.execute(q)
    return res.scalars().all()
