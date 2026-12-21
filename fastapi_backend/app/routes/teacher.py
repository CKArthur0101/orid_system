from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import func, and_, or_, cast, Integer, case

from app.database import get_async_session
from app.models import (
    User,
    ClassRoom,
    TeacherClassAssignment,
    StudentClassMembership,
    Reading,
    OridSession,
    OridChatMessage,
    OridSafetyEvent,
    OridWeekSubmission,
    OridFeedbackEvent,
    OridPostTestScore,
    OridBadgeEvent,
    OridWeeklyResearchSummary,
)
from app.schemas import (
    OridMessageRead,
    TeacherClassRead,
    TeacherClassOverview,
    TeacherStudentRow,
    TeacherStudentSummary,
    PostTestScoreUpsert,
    PostTestScoreRead,
    TeacherResearchOverview,
    ResearchSummaryCards,
    ResearchGroupComparisonRow,
    ResearchWeeklyTrendPoint,
    ResearchCompletionDistribution,
    ResearchStudentRow,
)
from app.services.experiment_cohort import is_research_observer, teacher_student_password
from app.users import current_active_user
from app.content.week_plan import (
    DEMO_WEEK,
    TOTAL_WEEKS,
    book_unit_for_week,
    first_week_of_book_unit,
    is_synthesis_week,
    task_type_for_week,
    weeks_in_book_unit,
    writable_stages,
)

router = APIRouter(tags=["teacher"])

READING_TITLE_TEMPLATE = "第 {week} 週（暫定教材）"

_ORID_SENDER_STUDENT = "student"
_ORID_SENDER_AI = "ai"


def _dialogue_rounds(st_count: int, ai_count: int) -> int:
    """一輪對話 = 學生一則 + AI 一則；以兩邊則數取小（可完整配對的輪數）。"""
    return min(max(0, st_count), max(0, ai_count))


def _student_ui_name(student: User) -> str:
    d = (student.display_name or "").strip()
    return d or student.email


def _dt_for_message_filter(dt: datetime | None) -> datetime | None:
    """OridChatMessage 為 naive UTC；OridWeekSubmission 為 aware — 查詢前統一為 naive UTC。"""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _book_unit_from_week(week: int) -> int:
    return book_unit_for_week(week)


async def _latest_orid_session_for_student_week(
    db: AsyncSession,
    student_id: UUID,
    week: int,
) -> OridSession | None:
    """
    book_unit 共用 session 後，reading_id 會隨學生進度指到「目前週」reading，
    教師切到第 1 週查看時不可再用 join Reading.title == 第 1 週 當唯一條件。
    """
    bu = _book_unit_from_week(week)
    title = READING_TITLE_TEMPLATE.format(week=week)
    r1 = await db.execute(
        select(OridSession)
        .where(OridSession.user_id == student_id, OridSession.book_unit == bu)
        .order_by(OridSession.created_at.desc())
        .limit(1)
    )
    s = r1.scalars().first()
    if s:
        return s
    r2 = await db.execute(
        select(OridSession)
        .join(Reading, OridSession.reading_id == Reading.id)
        .where(
            OridSession.user_id == student_id,
            Reading.title == title,
        )
        .order_by(OridSession.created_at.desc())
        .limit(1)
    )
    return r2.scalars().first()


async def _week_activity_start(
    db: AsyncSession,
    session: OridSession,
    week: int,
) -> datetime | None:
    """第 week 週對話開始時間（同 book_unit session 內；該書第一週為 session 建立時）。"""
    if week <= first_week_of_book_unit(week):
        return session.created_at

    prev_week = week - 1
    prev_sub_res = await db.execute(
        select(OridWeekSubmission).where(
            OridWeekSubmission.session_id == session.id,
            OridWeekSubmission.week == prev_week,
        )
    )
    prev_sub = prev_sub_res.scalars().first()
    if prev_sub and prev_sub.updated_at:
        return prev_sub.updated_at

    curr_sub_res = await db.execute(
        select(OridWeekSubmission).where(
            OridWeekSubmission.session_id == session.id,
            OridWeekSubmission.week == week,
        )
    )
    curr_sub = curr_sub_res.scalars().first()
    if curr_sub and curr_sub.created_at:
        # Chat created_at is naive UTC; submission timestamps are aware — normalize first.
        cutoff = _dt_for_message_filter(curr_sub.created_at)
        last_before_res = await db.execute(
            select(func.max(OridChatMessage.created_at)).where(
                OridChatMessage.session_id == session.id,
                OridChatMessage.created_at < cutoff,
            )
        )
        last_before = last_before_res.scalar()
        if last_before:
            return last_before

    return None


async def _week_chat_bounds(
    db: AsyncSession,
    session: OridSession,
    week: int,
) -> tuple[datetime | None, datetime | None]:
    """回傳 (lower, upper) 供篩選 OridChatMessage；lower 為 None 表示本週無可辨識對話。

    同一本書的幾週共用一個 session：該書第一週從 session 建立開始，之後每週
    從上一週存檔之後開始；若同書還有下一週，則以下一週開始為上界。
    """
    unit_weeks = weeks_in_book_unit(book_unit_for_week(week))
    if week <= min(unit_weeks):
        lower = _dt_for_message_filter(session.created_at)
    else:
        lower = _dt_for_message_filter(await _week_activity_start(db, session, week))
    upper = None
    if week < max(unit_weeks):
        upper = _dt_for_message_filter(await _week_activity_start(db, session, week + 1))
    return lower, upper


def _message_time_filters(
    *,
    lower: datetime | None,
    upper: datetime | None,
) -> tuple:
    if lower is None:
        return (OridChatMessage.id.is_(None),)
    clauses = [OridChatMessage.created_at >= lower]
    if upper is not None:
        clauses.append(OridChatMessage.created_at < upper)
    return tuple(clauses)


def _feedback_time_filters(
    *,
    lower: datetime | None,
    upper: datetime | None,
) -> tuple:
    if lower is None:
        return (OridFeedbackEvent.id.is_(None),)
    clauses = [OridFeedbackEvent.created_at >= lower]
    if upper is not None:
        clauses.append(OridFeedbackEvent.created_at < upper)
    return tuple(clauses)


async def _session_message_stats(
    db: AsyncSession,
    session: OridSession,
    week: int,
) -> tuple[int, datetime | None]:
    """依週次時間窗計算對話輪數與最後活動時間。"""
    lower, upper = await _week_chat_bounds(db, session, week)
    if lower is None:
        return 0, None

    st_sum = func.coalesce(
        func.sum(case((OridChatMessage.sender == _ORID_SENDER_STUDENT, 1), else_=0)),
        0,
    )
    ai_sum = func.coalesce(
        func.sum(case((OridChatMessage.sender == _ORID_SENDER_AI, 1), else_=0)),
        0,
    )
    time_filters = _message_time_filters(lower=lower, upper=upper)
    mc_res = await db.execute(
        select(
            st_sum.label("st_cnt"),
            ai_sum.label("ai_cnt"),
            func.max(OridChatMessage.created_at).label("last_at"),
        )
        .where(OridChatMessage.session_id == session.id, *time_filters)
    )
    mc_row = mc_res.mappings().first()
    if not mc_row:
        return 0, None
    interaction_count = _dialogue_rounds(
        int(mc_row["st_cnt"] or 0),
        int(mc_row["ai_cnt"] or 0),
    )
    return interaction_count, mc_row["last_at"]


async def _get_allowed_class_ids(db: AsyncSession, user: User) -> set[UUID]:
    if (getattr(user, "role", "student") or "student").lower() == "admin":
        q = await db.execute(select(ClassRoom.id))
        return set(q.scalars().all())

    if (getattr(user, "role", "student") or "student").lower() != "teacher":
        raise HTTPException(status_code=403, detail="Teacher access required")

    q = await db.execute(
        select(TeacherClassAssignment.class_id).where(TeacherClassAssignment.teacher_id == user.id)
    )
    return set(q.scalars().all())


def _require_research_observer(user: User) -> None:
    """研究分析 is only for the allclass observer account."""
    if not is_research_observer(user):
        raise HTTPException(status_code=403, detail="Research analysis requires observer access")


def _parse_writing_obj(content: str | None) -> dict | None:
    if not content:
        return None
    try:
        obj = json.loads(content)
    except Exception:
        return None
    return obj if isinstance(obj, dict) else None


def _has_synthesis_draft(content: str | None) -> bool:
    obj = _parse_writing_obj(content)
    if not obj:
        return False
    return bool(str(obj.get("synthesis_draft") or "").strip())


def _synthesis_feedback_passed(content: str | None) -> bool:
    """True when saved synthesis rubric levels all reach 達標 threshold (>=3)."""
    obj = _parse_writing_obj(content)
    if not obj:
        return False
    levels = obj.get("synthesis_rubric_levels")
    if not isinstance(levels, dict) or not levels:
        return False
    try:
        return all(int(v) >= 3 for v in levels.values())
    except (TypeError, ValueError):
        return False


def _expected_progress_units(week: int) -> int:
    """Denominator for teacher completion bars / rates this week."""
    if is_synthesis_week(week):
        return 1
    allowed = writable_stages(week)
    return max(1, len(allowed)) if allowed else 4


def _count_completed_stages(content: str | None, week: int | None = None) -> int:
    """Count units completed for the selected week (ORID writable stages or synthesis draft)."""
    if week is not None and is_synthesis_week(week):
        return 1 if _has_synthesis_draft(content) else 0
    obj = _parse_writing_obj(content)
    if not obj:
        return 0
    stages = obj.get("stages")
    if not isinstance(stages, dict):
        return 0
    allowed = writable_stages(week) if week is not None else ("O", "R", "I", "D")
    if not allowed:
        allowed = ("O", "R", "I", "D")
    done = 0
    for stage in allowed:
        stage_obj = stages.get(stage, {})
        d1 = str(stage_obj.get("d1", "")).strip() if isinstance(stage_obj, dict) else ""
        if d1:
            done += 1
    return done


def _stages_with_draft(content: str | None, week: int | None = None) -> list[str]:
    """Stage keys with draft text; for synthesis week returns ['SYNTHESIS'] when draft exists."""
    if week is not None and is_synthesis_week(week):
        return ["SYNTHESIS"] if _has_synthesis_draft(content) else []
    obj = _parse_writing_obj(content)
    if not obj:
        return []
    stages = obj.get("stages")
    if not isinstance(stages, dict):
        return []
    allowed = writable_stages(week) if week is not None else ("O", "R", "I", "D")
    if not allowed:
        allowed = ("O", "R", "I", "D")
    result = []
    for stage in allowed:
        stage_obj = stages.get(stage, {})
        d1 = str(stage_obj.get("d1", "")).strip() if isinstance(stage_obj, dict) else ""
        if d1:
            result.append(stage)
    return result


def _csv_bool(value: object) -> str:
    if value is True:
        return "true"
    if value is False:
        return "false"
    return ""


def _extract_submission_research_fields(content: str | None) -> dict[str, str]:
    fields: dict[str, str] = {}
    for stage in ("O", "R", "I", "D"):
        fields[f"{stage}_text"] = ""
        fields[f"{stage}_feedback_ok"] = ""
        fields[f"{stage}_feedback_ok_corrected"] = ""
        fields[f"{stage}_rubric_focus"] = ""
        fields[f"{stage}_rubric_level_estimate"] = ""
    # Badge snapshot
    fields["earned_badges"] = ""
    fields["research_correction_note"] = ""

    if not content:
        return fields
    try:
        obj = json.loads(content)
    except Exception:
        return fields
    if not isinstance(obj, dict):
        return fields

    stages = obj.get("stages")
    if isinstance(stages, dict):
        for stage in ("O", "R", "I", "D"):
            stage_obj = stages.get(stage)
            if not isinstance(stage_obj, dict):
                continue
            fields[f"{stage}_text"] = str(stage_obj.get("d1") or "").strip()
            feedback = stage_obj.get("feedback")
            if not isinstance(feedback, dict):
                continue
            d1_feedback = feedback.get("d1")
            if not isinstance(d1_feedback, dict):
                continue
            fields[f"{stage}_feedback_ok"] = _csv_bool(d1_feedback.get("ok"))
            # Default corrected = original until a research_corrections override exists.
            fields[f"{stage}_feedback_ok_corrected"] = fields[f"{stage}_feedback_ok"]
            meta = d1_feedback.get("meta")
            if isinstance(meta, dict):
                fields[f"{stage}_rubric_focus"] = str(meta.get("rubric_focus") or "").strip()
                fields[f"{stage}_rubric_level_estimate"] = str(meta.get("rubric_level_estimate") or "").strip()

    # Optional manual remediation block: original ok stays in *_feedback_ok.
    corrections = obj.get("research_corrections")
    if isinstance(corrections, dict):
        note = str(corrections.get("reason") or "").strip()
        fields["research_correction_note"] = note
        corr_stages = corrections.get("stages")
        if isinstance(corr_stages, dict):
            for stage in ("O", "R", "I", "D"):
                stage_corr = corr_stages.get(stage)
                if not isinstance(stage_corr, dict):
                    continue
                if "ok_corrected" in stage_corr:
                    fields[f"{stage}_feedback_ok_corrected"] = _csv_bool(
                        stage_corr.get("ok_corrected")
                    )

    # Badge snapshot from writing content
    earned_badges = obj.get("earnedBadges")
    if isinstance(earned_badges, list):
        fields["earned_badges"] = "|".join(str(b) for b in earned_badges)

    return fields


_STAGE_ORDER = {"NOT_STARTED": 0, "O": 1, "R": 2, "I": 3, "D": 4}
_STAGE_BY_ORDER = {0: "NOT_STARTED", 1: "O", 2: "R", 3: "I", 4: "D"}


def _teacher_display_stage(
    *,
    stages_with_draft: list[str] | None = None,
    week: int | None = None,
) -> str:
    """教師「目前階段」：有字的最遠 ORID 段；整合週有 synthesis_draft → SYNTHESIS。

    與是否有聊天、教練游標無關；實驗組／對照組同一規則。
    """
    if week is not None and is_synthesis_week(week):
        return "SYNTHESIS" if "SYNTHESIS" in (stages_with_draft or []) else "NOT_STARTED"
    furthest = 0
    for key in stages_with_draft or []:
        stage = (key or "").strip().upper()
        if stage in _STAGE_ORDER and stage != "NOT_STARTED":
            furthest = max(furthest, _STAGE_ORDER[stage])
    return _STAGE_BY_ORDER.get(furthest, "NOT_STARTED")


@router.get("/me/classes", response_model=list[TeacherClassRead])
async def teacher_me_classes(
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    class_ids = await _get_allowed_class_ids(db, user)
    if not class_ids:
        return []
    q = await db.execute(
        select(ClassRoom)
        .where(ClassRoom.id.in_(class_ids), ClassRoom.archived_at.is_(None))
        .order_by(
            case((ClassRoom.external_code == "demo", 0), else_=1),
            ClassRoom.name.asc(),
            ClassRoom.created_at.asc(),
        )
    )
    return q.scalars().all()


@router.get("/classes/{class_id}/overview", response_model=TeacherClassOverview)
async def teacher_class_overview(
    class_id: UUID,
    week: int = Query(1, ge=DEMO_WEEK, le=TOTAL_WEEKS),
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    class_ids = await _get_allowed_class_ids(db, user)
    if class_id not in class_ids:
        raise HTTPException(status_code=403, detail="Class not assigned")

    class_row = await db.execute(select(ClassRoom).where(ClassRoom.id == class_id))
    classroom = class_row.scalars().first()
    if not classroom:
        raise HTTPException(status_code=404, detail="Class not found")

    # ── 1. All students in class ─────────────────────────────────────────────
    student_rows = await db.execute(
        select(User, StudentClassMembership.seat_no)
        .join(StudentClassMembership, StudentClassMembership.student_id == User.id)
        .where(
            StudentClassMembership.class_id == class_id,
            User.research_excluded.is_(False),
        )
        .order_by(StudentClassMembership.seat_no.asc().nulls_last(), User.email.asc())
    )
    student_pairs = student_rows.all()
    students = [row[0] for row in student_pairs]
    seat_by_student = {row[0].id: row[1] for row in student_pairs}
    if not students:
        return TeacherClassOverview(
            class_id=classroom.id,
            class_name=classroom.name,
            week=week,
            total_students=0,
            active_students=0,
            completion_rate=0.0,
            feedback_ok_rate=0.0,
            stage_distribution={"NOT_STARTED": 0, "O": 0, "R": 0, "I": 0, "D": 0},
            students=[],
        )

    student_ids = [s.id for s in students]
    reading_title = READING_TITLE_TEMPLATE.format(week=week)
    bu = _book_unit_from_week(week)

    # ── 2. Latest session per student（book_unit 優先；舊資料 fallback title）──
    subq = (
        select(
            OridSession,
            func.row_number()
            .over(
                partition_by=OridSession.user_id,
                order_by=OridSession.created_at.desc(),
            )
            .label("rn"),
        )
        .outerjoin(Reading, OridSession.reading_id == Reading.id)
        .where(
            OridSession.user_id.in_(student_ids),
            or_(
                OridSession.book_unit == bu,
                and_(
                    OridSession.book_unit.is_(None),
                    Reading.title == reading_title,
                ),
            ),
        )
        .subquery()
    )
    latest_sessions_res = await db.execute(select(subq).where(subq.c.rn == 1))
    session_rows = latest_sessions_res.mappings().all()

    session_by_student: dict[UUID, dict] = {}
    session_ids: list[UUID] = []
    for row in session_rows:
        uid = row["user_id"]
        sid = row["id"]
        session_by_student[uid] = {"id": sid, "current_stage": row["current_stage"] or "O"}
        session_ids.append(sid)

    # ── 3. 對話輪數 per session（依週次時間窗；一輪 = 學生一則 + AI 一則）──
    msg_counts: dict[UUID, int] = {}
    last_activity: dict[UUID, object] = {}
    sessions_by_id: dict[UUID, OridSession] = {}
    week_bounds_by_session: dict[UUID, tuple[datetime | None, datetime | None]] = {}
    if session_ids:
        sess_res = await db.execute(select(OridSession).where(OridSession.id.in_(session_ids)))
        for sess in sess_res.scalars().all():
            sessions_by_id[sess.id] = sess
        for sid in session_ids:
            sess = sessions_by_id.get(sid)
            if not sess:
                continue
            week_bounds_by_session[sid] = await _week_chat_bounds(db, sess, week)
            rounds, last_at = await _session_message_stats(db, sess, week)
            msg_counts[sid] = rounds
            last_activity[sid] = last_at

    # ── 4. Writing completion + draft presence per stage (per student) ────────
    writing_stages: dict[UUID, int] = {}
    draft_stages_by_student: dict[UUID, list[str]] = {}
    writing_content_by_student: dict[UUID, str | None] = {}
    if session_ids:
        w_res = await db.execute(
            select(OridWeekSubmission).where(
                OridWeekSubmission.user_id.in_(student_ids),
                OridWeekSubmission.session_id.in_(session_ids),
                OridWeekSubmission.week == week,
            )
        )
        for row in w_res.scalars().all():
            uid = row.user_id
            writing_content_by_student[uid] = row.content
            writing_stages[uid] = _count_completed_stages(row.content, week)
            draft_stages_by_student[uid] = _stages_with_draft(row.content, week)

    # ── 5. Feedback analytics per student (from orid_feedback_events) ────────
    # click_count = total events; ok_count = events where ok=true;
    # ok_stages = distinct writable-week stages with ≥1 ok (synthesis: rubric / ALL)
    feedback_clicks: dict[UUID, int] = {}
    feedback_ok_counts: dict[UUID, int] = {}
    feedback_ok_stages: dict[UUID, int] = {}
    ok_stage_sets: dict[UUID, set[str]] = {}
    expected_units = _expected_progress_units(week)
    week_writable = set(writable_stages(week)) if not is_synthesis_week(week) else set()
    if session_ids:
        feedback_windows = []
        for sid in session_ids:
            lower, upper = week_bounds_by_session.get(sid, (None, None))
            if lower is None:
                continue
            feedback_windows.append(
                and_(
                    OridFeedbackEvent.session_id == sid,
                    *_feedback_time_filters(lower=lower, upper=upper),
                )
            )
        if feedback_windows:
            fb_res = await db.execute(
                select(
                    OridFeedbackEvent.user_id,
                    OridFeedbackEvent.stage,
                    OridFeedbackEvent.ok,
                ).where(or_(*feedback_windows))
            )
            for fb_row in fb_res.mappings().all():
                uid = fb_row["user_id"]
                feedback_clicks[uid] = feedback_clicks.get(uid, 0) + 1
                if fb_row["ok"]:
                    feedback_ok_counts[uid] = feedback_ok_counts.get(uid, 0) + 1
                    st = str(fb_row["stage"] or "").strip().upper()
                    if st:
                        ok_stage_sets.setdefault(uid, set()).add(st)

    for uid, stages_ok in ok_stage_sets.items():
        if is_synthesis_week(week):
            feedback_ok_stages[uid] = (
                1
                if (_synthesis_feedback_passed(writing_content_by_student.get(uid)) or bool(stages_ok & {"ALL", "A"}))
                else 0
            )
        else:
            feedback_ok_stages[uid] = len(stages_ok & week_writable)

    if is_synthesis_week(week):
        for uid, content in writing_content_by_student.items():
            if uid not in feedback_ok_stages and _synthesis_feedback_passed(content):
                feedback_ok_stages[uid] = 1

    safety_counts: dict[UUID, int] = {}
    high_risk_safety_counts: dict[UUID, int] = {}
    if session_ids:
        safety_res = await db.execute(
            select(
                OridSafetyEvent.user_id,
                func.count(OridSafetyEvent.id).label("event_count"),
                func.sum(case((OridSafetyEvent.level >= 3, 1), else_=0)).label("high_risk_count"),
            )
            .where(
                OridSafetyEvent.session_id.in_(session_ids),
                OridSafetyEvent.week == week,
            )
            .group_by(OridSafetyEvent.user_id)
        )
        for safety_row in safety_res.mappings().all():
            uid = safety_row["user_id"]
            safety_counts[uid] = int(safety_row["event_count"] or 0)
            high_risk_safety_counts[uid] = int(safety_row["high_risk_count"] or 0)

    # ── 6. 本週任務「曾動筆」人數（ORID：可寫段；整合：有整合稿）──────────────
    if is_synthesis_week(week):
        stage_distribution = {"NOT_STARTED": 0, "SYNTHESIS": 0}
        for student in students:
            keys_list = draft_stages_by_student.get(student.id, [])
            if "SYNTHESIS" in keys_list:
                stage_distribution["SYNTHESIS"] += 1
            else:
                stage_distribution["NOT_STARTED"] += 1
    else:
        dist_keys = list(writable_stages(week) or ("O", "R", "I", "D"))
        stage_distribution = {"NOT_STARTED": 0, **{k: 0 for k in dist_keys}}
        for student in students:
            keys_list = draft_stages_by_student.get(student.id, [])
            if not keys_list:
                stage_distribution["NOT_STARTED"] += 1
            else:
                for st in dist_keys:
                    if st in keys_list:
                        stage_distribution[st] += 1

    # ── 7. Assemble rows ───────────────────────────────────────────────────────
    valid_row_stages = {"NOT_STARTED", "O", "R", "I", "D", "SYNTHESIS"}
    rows: list[TeacherStudentRow] = []

    for student in students:
        sess = session_by_student.get(student.id)
        sid = sess["id"] if sess else None
        interaction_count = msg_counts.get(sid, 0) if sid else 0
        w_done = writing_stages.get(student.id, 0)
        stage = _teacher_display_stage(
            stages_with_draft=draft_stages_by_student.get(student.id, []),
            week=week,
        )
        stage = stage if stage in valid_row_stages else "NOT_STARTED"
        ok_stages_n = feedback_ok_stages.get(student.id, 0)
        if is_synthesis_week(week) and ok_stages_n == 0:
            if _synthesis_feedback_passed(writing_content_by_student.get(student.id)):
                ok_stages_n = 1

        rows.append(
            TeacherStudentRow(
                student_id=student.id,
                student_email=student.email,
                student_display_name=_student_ui_name(student),
                seat_no=seat_by_student.get(student.id),
                login_password=teacher_student_password(student),
                current_stage=stage,
                interaction_count=interaction_count,
                writing_completed_stages=w_done,
                last_activity_at=last_activity.get(sid) if sid else None,
                feedback_click_count=feedback_clicks.get(student.id, 0),
                feedback_ok_count=feedback_ok_counts.get(student.id, 0),
                feedback_ok_stages=ok_stages_n,
                safety_event_count=safety_counts.get(student.id, 0),
                high_risk_safety_event_count=high_risk_safety_counts.get(student.id, 0),
            )
        )

    total_students = len(rows)
    active_students = sum(1 for r in rows if r.interaction_count > 0)
    completed_students = sum(1 for r in rows if r.writing_completed_stages >= expected_units)
    completion_rate = (completed_students / total_students) if total_students else 0.0
    fb_ok_students = sum(1 for r in rows if r.feedback_ok_stages >= expected_units)
    feedback_ok_rate = (fb_ok_students / total_students) if total_students else 0.0

    return TeacherClassOverview(
        class_id=classroom.id,
        class_name=classroom.name,
        week=week,
        total_students=total_students,
        active_students=active_students,
        completion_rate=round(completion_rate, 4),
        feedback_ok_rate=round(feedback_ok_rate, 4),
        expected_units=expected_units,
        task_kind=task_type_for_week(week),
        stage_distribution=stage_distribution,
        students=rows,
    )


@router.get("/classes/{class_id}/students/{student_id}/summary", response_model=TeacherStudentSummary)
async def teacher_student_summary(
    class_id: UUID,
    student_id: UUID,
    week: int = Query(1, ge=DEMO_WEEK, le=TOTAL_WEEKS),
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    class_ids = await _get_allowed_class_ids(db, user)
    if class_id not in class_ids:
        raise HTTPException(status_code=403, detail="Class not assigned")

    member = await db.execute(
        select(StudentClassMembership).where(
            StudentClassMembership.class_id == class_id,
            StudentClassMembership.student_id == student_id,
        )
    )
    if not member.scalars().first():
        raise HTTPException(status_code=404, detail="Student not in class")

    stu = await db.execute(select(User).where(User.id == student_id))
    student = stu.scalars().first()
    if not student or student.research_excluded:
        raise HTTPException(status_code=404, detail="Student not found")

    session = await _latest_orid_session_for_student_week(db, student_id, week)

    interaction_count = 0
    writing_completed_stages = 0
    stages_with_draft_list: list[str] = []
    last_activity_at = None
    feedback_click_count = 0
    feedback_ok_count = 0
    feedback_ok_stages = 0
    safety_event_count = 0
    high_risk_safety_event_count = 0
    prompt_view_count = 0
    submitted_fields = _extract_submission_research_fields(None)
    writing_content: str | None = None

    if session:
        interaction_count, last_activity_at = await _session_message_stats(db, session, week)
        prompt_res = await db.execute(
            select(OridWeeklyResearchSummary.guide_use_count).where(
                OridWeeklyResearchSummary.user_id == student_id,
                OridWeeklyResearchSummary.session_id == session.id,
                OridWeeklyResearchSummary.week == week,
            )
        )
        prompt_view_count = int(prompt_res.scalar() or 0)
        feedback_lower, feedback_upper = await _week_chat_bounds(db, session, week)
        writing_res = await db.execute(
            select(OridWeekSubmission).where(
                OridWeekSubmission.user_id == student_id,
                OridWeekSubmission.session_id == session.id,
                OridWeekSubmission.week == week,
            )
        )
        writing = writing_res.scalars().first()
        writing_content = writing.content if writing else None
        writing_completed_stages = _count_completed_stages(writing_content, week)
        stages_with_draft_list = _stages_with_draft(writing_content, week)
        submitted_fields = _extract_submission_research_fields(writing_content)

        # Feedback analytics from analytics tables (scoped to this week's writable units)
        if feedback_lower is not None:
            fb_res = await db.execute(
                select(
                    OridFeedbackEvent.stage,
                    OridFeedbackEvent.ok,
                ).where(
                    OridFeedbackEvent.session_id == session.id,
                    *_feedback_time_filters(lower=feedback_lower, upper=feedback_upper),
                )
            )
            ok_stages: set[str] = set()
            for fb_row in fb_res.mappings().all():
                feedback_click_count += 1
                if fb_row["ok"]:
                    feedback_ok_count += 1
                    st = str(fb_row["stage"] or "").strip().upper()
                    if st:
                        ok_stages.add(st)
            if is_synthesis_week(week):
                feedback_ok_stages = (
                    1
                    if (_synthesis_feedback_passed(writing_content) or bool(ok_stages & {"ALL", "A"}))
                    else 0
                )
            else:
                feedback_ok_stages = len(ok_stages & set(writable_stages(week) or ()))
        elif is_synthesis_week(week) and _synthesis_feedback_passed(writing_content):
            feedback_ok_stages = 1

        safety_res = await db.execute(
            select(
                func.count(OridSafetyEvent.id).label("event_count"),
                func.sum(case((OridSafetyEvent.level >= 3, 1), else_=0)).label("high_risk_count"),
            ).where(
                OridSafetyEvent.session_id == session.id,
                OridSafetyEvent.week == week,
            )
        )
        safety_row = safety_res.mappings().first()
        safety_event_count = int((safety_row["event_count"] if safety_row else None) or 0)
        high_risk_safety_event_count = int(
            (safety_row["high_risk_count"] if safety_row else None) or 0
        )

    stage = _teacher_display_stage(stages_with_draft=stages_with_draft_list, week=week)
    if stage not in {"NOT_STARTED", "O", "R", "I", "D", "SYNTHESIS"}:
        stage = "NOT_STARTED"

    stage_texts = {
        "O": submitted_fields.get("O_text", ""),
        "R": submitted_fields.get("R_text", ""),
        "I": submitted_fields.get("I_text", ""),
        "D": submitted_fields.get("D_text", ""),
    }
    if is_synthesis_week(week):
        syn_obj = _parse_writing_obj(writing_content)
        if syn_obj:
            stage_texts["SYNTHESIS"] = str(syn_obj.get("synthesis_draft") or "")

    return TeacherStudentSummary(
        class_id=class_id,
        student_id=student_id,
        student_email=student.email,
        student_display_name=_student_ui_name(student),
        week=week,
        current_stage=stage,
        interaction_count=interaction_count,
        writing_completed_stages=writing_completed_stages,
        expected_units=_expected_progress_units(week),
        task_kind=task_type_for_week(week),
        stages_with_draft=stages_with_draft_list,
        stage_texts=stage_texts,
        last_activity_at=last_activity_at,
        feedback_click_count=feedback_click_count,
        feedback_ok_count=feedback_ok_count,
        feedback_ok_stages=feedback_ok_stages,
        safety_event_count=safety_event_count,
        high_risk_safety_event_count=high_risk_safety_event_count,
        condition=_research_condition_for_student(student),
        prompt_view_count=prompt_view_count,
    )



@router.get(
    "/classes/{class_id}/students/{student_id}/chat-messages",
    response_model=list[OridMessageRead],
)
async def teacher_student_chat_messages(
    class_id: UUID,
    student_id: UUID,
    week: int = Query(1, ge=DEMO_WEEK, le=TOTAL_WEEKS),
    limit: int = Query(500, ge=1, le=2000),
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    """該週與個人摘要相同的 ORID session 之寫作教練對話紀錄（依時間正序）。"""
    class_ids = await _get_allowed_class_ids(db, user)
    if class_id not in class_ids:
        raise HTTPException(status_code=403, detail="Class not assigned")

    member = await db.execute(
        select(StudentClassMembership)
        .join(User, User.id == StudentClassMembership.student_id)
        .where(
            StudentClassMembership.class_id == class_id,
            StudentClassMembership.student_id == student_id,
            User.research_excluded.is_(False),
        )
    )
    if not member.scalars().first():
        raise HTTPException(status_code=404, detail="Student not in class")

    session = await _latest_orid_session_for_student_week(db, student_id, week)
    if not session:
        return []

    lower, upper = await _week_chat_bounds(db, session, week)
    if lower is None:
        return []

    time_filters = _message_time_filters(lower=lower, upper=upper)
    res = await db.execute(
        select(OridChatMessage)
        .where(OridChatMessage.session_id == session.id, *time_filters)
        .order_by(OridChatMessage.created_at.asc())
        .limit(limit)
    )
    return res.scalars().all()


# ── Post-test score endpoints ────────────────────────────────────────────────

@router.get(
    "/classes/{class_id}/students/{student_id}/post-test",
    response_model=list[PostTestScoreRead],
)
async def get_post_test_scores(
    class_id: UUID,
    student_id: UUID,
    week: int = Query(1, ge=1, le=TOTAL_WEEKS),
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    class_ids = await _get_allowed_class_ids(db, user)
    if class_id not in class_ids:
        raise HTTPException(status_code=403, detail="Class not assigned")

    res = await db.execute(
        select(OridPostTestScore).where(
            OridPostTestScore.student_id == student_id,
            OridPostTestScore.class_id == class_id,
            OridPostTestScore.week == week,
        ).order_by(OridPostTestScore.stage)
    )
    return res.scalars().all()


@router.put(
    "/classes/{class_id}/students/{student_id}/post-test",
    response_model=PostTestScoreRead,
)
async def upsert_post_test_score(
    class_id: UUID,
    student_id: UUID,
    payload: PostTestScoreUpsert,
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    """Create or update a single post-test score entry (student × week × stage)."""
    class_ids = await _get_allowed_class_ids(db, user)
    if class_id not in class_ids:
        raise HTTPException(status_code=403, detail="Class not assigned")

    existing_res = await db.execute(
        select(OridPostTestScore).where(
            OridPostTestScore.student_id == student_id,
            OridPostTestScore.class_id == class_id,
            OridPostTestScore.week == payload.week,
            OridPostTestScore.stage == payload.stage,
        )
    )
    existing = existing_res.scalars().first()

    if existing:
        existing.score = payload.score
        existing.max_score = payload.max_score
        existing.rubric_id = payload.rubric_id
        existing.note = payload.note
        existing.grader_id = user.id
        await db.commit()
        await db.refresh(existing)
        return existing
    else:
        new_score = OridPostTestScore(
            id=uuid4(),
            student_id=student_id,
            grader_id=user.id,
            class_id=class_id,
            week=payload.week,
            stage=payload.stage,
            rubric_id=payload.rubric_id,
            score=payload.score,
            max_score=payload.max_score,
            note=payload.note,
        )
        db.add(new_score)
        await db.commit()
        await db.refresh(new_score)
        return new_score


@router.get("/rubric")
async def get_writing_rubric(
    week: int = Query(1, ge=DEMO_WEEK, le=TOTAL_WEEKS),
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    """
    Return the code-shipped unified writing rubric for known experiment weeks.

    Stored reading packs may contain rubric snapshots from an older deployment,
    so the executable in-code configuration must take precedence.
    """
    await _get_allowed_class_ids(db, user)  # auth check

    rubric: dict = {}
    try:
        from app.routes.orid import BOOK_PACK_BY_WEEK
        rubric = (BOOK_PACK_BY_WEEK.get(week) or {}).get("writing_rubric") or {}
    except Exception:
        pass

    if not rubric:
        reading_title = READING_TITLE_TEMPLATE.format(week=week)
        r_res = await db.execute(
            select(Reading)
            .where(Reading.title == reading_title)
            .order_by(Reading.created_at.desc())
            .limit(1)
        )
        reading = r_res.scalars().first()
    else:
        reading = None

    if reading and (reading.content or "").strip():
        try:
            from app.routes.orid import load_book_pack_from_reading
            bp = load_book_pack_from_reading(reading)
            rubric = (bp or {}).get("writing_rubric") or {}
        except Exception:
            pass

    return {"week": week, "writing_rubric": rubric}


@router.get("/classes/{class_id}/export")
async def export_class_csv(
    class_id: UUID,
    week: int = Query(1, ge=DEMO_WEEK, le=TOTAL_WEEKS),
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    """Download a CSV with per-student analytics and post-test scores for the given week."""
    class_ids = await _get_allowed_class_ids(db, user)
    if class_id not in class_ids:
        raise HTTPException(status_code=403, detail="Class not assigned")

    class_row = await db.execute(select(ClassRoom).where(ClassRoom.id == class_id))
    classroom = class_row.scalars().first()
    if not classroom:
        raise HTTPException(status_code=404, detail="Class not found")

    # Reuse overview to get per-student analytics
    from app.routes.teacher import teacher_class_overview
    overview = await teacher_class_overview(class_id, week, db, user)

    # Post-test scores: fetch all for this class+week
    pts_res = await db.execute(
        select(OridPostTestScore).where(
            OridPostTestScore.class_id == class_id,
            OridPostTestScore.week == week,
        )
    )
    pt_scores_raw = pts_res.scalars().all()
    # index: student_id → stage → score
    pt_by_student: dict[UUID, dict[str, int]] = {}
    for pt in pt_scores_raw:
        pt_by_student.setdefault(pt.student_id, {})[pt.stage] = pt.score

    student_ids = [row.student_id for row in overview.students]
    submission_fields_by_student: dict[UUID, dict[str, str]] = {}
    if student_ids:
        sub_res = await db.execute(
            select(OridWeekSubmission)
            .where(
                OridWeekSubmission.user_id.in_(student_ids),
                OridWeekSubmission.week == week,
            )
            .order_by(OridWeekSubmission.updated_at.desc())
        )
        for submission in sub_res.scalars().all():
            if submission.user_id not in submission_fields_by_student:
                submission_fields_by_student[submission.user_id] = _extract_submission_research_fields(submission.content)

    # Fetch user orid_condition
    condition_by_student: dict[UUID, str] = {}
    if student_ids:
        user_res = await db.execute(select(User.id, User.orid_condition).where(User.id.in_(student_ids)))
        for uid_val, cond in user_res.all():
            condition_by_student[uid_val] = str(cond or "experimental")

    # Fetch badge events per student per week
    badge_events_by_student: dict[UUID, list[OridBadgeEvent]] = {}
    if student_ids:
        badge_res = await db.execute(
            select(OridBadgeEvent)
            .where(
                OridBadgeEvent.user_id.in_(student_ids),
                OridBadgeEvent.week == week,
            )
            .order_by(OridBadgeEvent.created_at.asc())
        )
        for evt in badge_res.scalars().all():
            badge_events_by_student.setdefault(evt.user_id, []).append(evt)

    def _badge_events_to_fields(events: list[OridBadgeEvent]) -> dict[str, str]:
        fields: dict[str, str] = {}
        badge_ids = ["badge_start", "badge_30", "badge_60", "badge_90"]
        for bid in badge_ids:
            earned_evt = next((e for e in events if e.badge_id == bid), None)
            fields[f"{bid}_earned"] = "1" if earned_evt else "0"
            fields[f"{bid}_earned_at"] = earned_evt.created_at.isoformat() if earned_evt else ""
        fields["badge_feedback_count"] = str(max((e.feedback_count or 0) for e in events) if events else 0)
        fields["badge_prompt_view_count"] = str(max((e.prompt_view_count or 0) for e in events) if events else 0)
        fields["badge_word_count"] = str(max((e.word_count or 0) for e in events) if events else 0)
        return fields

    output = io.StringIO()
    writer = csv.writer(output)
    research_headers: list[str] = []
    for stage in ("O", "R", "I", "D"):
        research_headers.extend(
            [
                f"{stage}_text",
                f"{stage}_feedback_ok",
                f"{stage}_feedback_ok_corrected",
                f"{stage}_rubric_focus",
                f"{stage}_rubric_level_estimate",
            ]
        )
    research_headers.append("research_correction_note")
    badge_headers = [
        "badge_start_earned", "badge_start_earned_at",
        "badge_30_earned", "badge_30_earned_at",
        "badge_60_earned", "badge_60_earned_at",
        "badge_90_earned", "badge_90_earned_at",
        "badge_feedback_count",
        "badge_prompt_view_count", "badge_word_count",
    ]
    writer.writerow([
        "姓名", "學生信箱", "研究組別", "目前階段", "對話輪數",
        "寫作完成格數", "回饋點擊次數", "回饋通過次數", "回饋通過格數",
        "後測_O", "後測_R", "後測_I", "後測_D", "後測_ALL",
        "earned_badges_participation",
        *research_headers,
        *badge_headers,
    ])
    for row in overview.students:
        uid = row.student_id
        pts = pt_by_student.get(uid, {})
        research_fields = submission_fields_by_student.get(uid, _extract_submission_research_fields(None))
        badge_fields = _badge_events_to_fields(badge_events_by_student.get(uid, []))
        condition_label = condition_by_student.get(uid, "experimental")
        writer.writerow([
            row.student_display_name,
            row.student_email,
            condition_label,
            row.current_stage,
            row.interaction_count,
            row.writing_completed_stages,
            row.feedback_click_count,
            row.feedback_ok_count,
            row.feedback_ok_stages,
            pts.get("O", ""),
            pts.get("R", ""),
            pts.get("I", ""),
            pts.get("D", ""),
            pts.get("ALL", ""),
            research_fields.get("earned_badges", ""),
            *(research_fields.get(h, "") for h in research_headers),
            *(badge_fields.get(h, "") for h in badge_headers),
        ])

    output.seek(0)
    filename = f"class_{classroom.name}_week{week}.csv"
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv; charset=utf-8-sig",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ── Research dashboard (ORID Teacher Research MVP) ──────────────────────────
# Built on OridWeeklyResearchSummary (one row per student × week × session).
# Separate from the monitoring overview/export above — does not replace them.

def _avg(values: list[float]) -> float:
    return round(sum(values) / len(values), 2) if values else 0.0


def _research_condition_for_student(student: User) -> str:
    return "control" if (student.orid_condition or "experimental") == "control" else "experimental"


def _research_task_type_for_week(week: int) -> str:
    return task_type_for_week(week)


def _empty_research_student_row(student: User, week: int) -> ResearchStudentRow:
    return ResearchStudentRow(
        student_id=student.id,
        student_email=student.email,
        student_display_name=_student_ui_name(student),
        condition=_research_condition_for_student(student),
        week=week,
        task_type=_research_task_type_for_week(week),
        word_count=0,
        save_count=0,
        revision_count=0,
        guide_use_count=0,
        badge_count=0,
        is_submitted=False,
    )


def _summary_to_research_student_row(
    summary: OridWeeklyResearchSummary,
    student_by_id: dict[UUID, User],
) -> ResearchStudentRow | None:
    student = student_by_id.get(summary.user_id)
    if student is None:
        return None
    return ResearchStudentRow(
        student_id=summary.user_id,
        student_email=student.email,
        student_display_name=_student_ui_name(student),
        condition=(
            "control"
            if (summary.condition or _research_condition_for_student(student)) == "control"
            else "experimental"
        ),
        week=summary.week,
        task_type=summary.task_type or _research_task_type_for_week(summary.week),
        word_count=summary.word_count,
        save_count=summary.save_count,
        revision_count=summary.revision_count,
        guide_use_count=summary.guide_use_count,
        badge_count=summary.badge_count,
        is_submitted=summary.is_submitted,
    )


def _fill_missing_research_student_rows(
    rows: list[ResearchStudentRow],
    *,
    students: list[User],
    weeks: list[int],
) -> list[ResearchStudentRow]:
    filled = list(rows)
    existing = {(row.student_id, row.week) for row in filled}
    for wk in weeks:
        for student in students:
            key = (student.id, wk)
            if key in existing:
                continue
            filled.append(_empty_research_student_row(student, wk))
            existing.add(key)
    filled.sort(key=lambda row: (row.student_email, row.week))
    return filled


async def teacher_research_overview(
    class_id: UUID,
    week: int | None,
    db: AsyncSession,
    user: User,
) -> TeacherResearchOverview:
    _require_research_observer(user)
    class_ids = await _get_allowed_class_ids(db, user)
    if class_id not in class_ids:
        raise HTTPException(status_code=403, detail="Class not assigned")

    class_row = await db.execute(select(ClassRoom).where(ClassRoom.id == class_id))
    classroom = class_row.scalars().first()
    if not classroom:
        raise HTTPException(status_code=404, detail="Class not found")

    student_res = await db.execute(
        select(User)
        .join(StudentClassMembership, StudentClassMembership.student_id == User.id)
        .where(
            StudentClassMembership.class_id == class_id,
            User.research_excluded.is_(False),
        )
        .order_by(User.email.asc())
    )
    students = student_res.scalars().all()
    student_ids = [s.id for s in students]
    student_by_id = {s.id: s for s in students}

    if not students:
        return TeacherResearchOverview(
            class_id=classroom.id,
            class_name=classroom.name,
            week=week,
            summary_cards=ResearchSummaryCards(
                total_students=0, experimental_count=0, control_count=0,
                submitted_count=0, submission_rate=0.0, avg_guide_use_count=0.0,
            ),
            group_comparison=[],
            weekly_trends=[],
            completion_distribution=ResearchCompletionDistribution(submitted=0, not_submitted=0),
            student_rows=[],
        )

    experimental_count = sum(1 for s in students if _research_condition_for_student(s) != "control")
    control_count = len(students) - experimental_count

    # Rows in scope for cards / group comparison / completion / student table.
    # `week=None` means "aggregated across weeks 1–7" (each student-week row is
    # one data point) — weekly_trends below always spans all 7 weeks regardless.
    scope_stmt = select(OridWeeklyResearchSummary).where(
        OridWeeklyResearchSummary.user_id.in_(student_ids)
    )
    if week is not None:
        scope_stmt = scope_stmt.where(OridWeeklyResearchSummary.week == week)
    scope_rows = (await db.execute(scope_stmt)).scalars().all()

    scope_student_rows = [
        row
        for row in (_summary_to_research_student_row(r, student_by_id) for r in scope_rows)
        if row is not None
    ]
    scope_weeks = [week] if week is not None else (sorted({row.week for row in scope_student_rows}) or [1])
    student_rows_out = _fill_missing_research_student_rows(
        scope_student_rows,
        students=students,
        weeks=scope_weeks,
    )

    total_rows = len(student_rows_out)
    submitted_count = sum(1 for r in student_rows_out if r.is_submitted)
    summary_cards = ResearchSummaryCards(
        total_students=len(students),
        experimental_count=experimental_count,
        control_count=control_count,
        submitted_count=submitted_count,
        submission_rate=round(submitted_count / total_rows, 4) if total_rows else 0.0,
        avg_guide_use_count=_avg([r.guide_use_count for r in student_rows_out]),
    )

    group_comparison: list[ResearchGroupComparisonRow] = []
    for cond in ("experimental", "control"):
        cond_rows = [r for r in student_rows_out if (r.condition or "experimental") == cond]
        cond_submitted = sum(1 for r in cond_rows if r.is_submitted)
        group_comparison.append(
            ResearchGroupComparisonRow(
                condition=cond,
                student_count=len({r.student_id for r in cond_rows}),
                avg_word_count=_avg([r.word_count for r in cond_rows]),
                avg_save_count=_avg([r.save_count for r in cond_rows]),
                avg_revision_count=_avg([r.revision_count for r in cond_rows]),
                avg_guide_use_count=_avg([r.guide_use_count for r in cond_rows]),
                avg_badge_count=_avg([r.badge_count for r in cond_rows]),
                submission_rate=round(cond_submitted / len(cond_rows), 4) if cond_rows else 0.0,
            )
        )

    trend_res = await db.execute(
        select(OridWeeklyResearchSummary).where(OridWeeklyResearchSummary.user_id.in_(student_ids))
    )
    trend_rows = trend_res.scalars().all()
    trend_student_rows = [
        row
        for row in (_summary_to_research_student_row(r, student_by_id) for r in trend_rows)
        if row is not None
    ]
    trend_weeks = {row.week for row in trend_student_rows}
    weekly_trends: list[ResearchWeeklyTrendPoint] = []
    for wk in range(1, TOTAL_WEEKS + 1):
        if wk not in trend_weeks:
            continue
        wk_rows = _fill_missing_research_student_rows(
            [r for r in trend_student_rows if r.week == wk],
            students=students,
            weeks=[wk],
        )
        for cond in ("experimental", "control"):
            rows = [r for r in wk_rows if (r.condition or "experimental") == cond]
            if not rows:
                continue
            weekly_trends.append(
                ResearchWeeklyTrendPoint(
                    week=wk,
                    condition=cond,
                    avg_word_count=_avg([r.word_count for r in rows]),
                    avg_save_count=_avg([r.save_count for r in rows]),
                    avg_revision_count=_avg([r.revision_count for r in rows]),
                    avg_guide_use_count=_avg([r.guide_use_count for r in rows]),
                    avg_badge_count=_avg([r.badge_count for r in rows]),
                    student_count=len({r.student_id for r in rows}),
                )
            )

    completion_distribution = ResearchCompletionDistribution(
        submitted=submitted_count,
        not_submitted=total_rows - submitted_count,
    )

    return TeacherResearchOverview(
        class_id=classroom.id,
        class_name=classroom.name,
        week=week,
        summary_cards=summary_cards,
        group_comparison=group_comparison,
        weekly_trends=weekly_trends,
        completion_distribution=completion_distribution,
        student_rows=student_rows_out,
    )


@router.get("/classes/{class_id}/research-overview", response_model=TeacherResearchOverview)
async def get_teacher_research_overview(
    class_id: UUID,
    week: int | None = Query(None, ge=1, le=TOTAL_WEEKS),
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    """Research-analysis data for the "研究分析" tab: guiding-method (condition)
    vs. writing engagement/revision, built from OridWeeklyResearchSummary.
    `week` omitted → aggregated across weeks 1–7 (weekly_trends always spans
    all 7 weeks regardless, since that is its purpose)."""
    return await teacher_research_overview(class_id, week, db, user)


@router.get("/classes/{class_id}/research-export")
async def export_research_csv(
    class_id: UUID,
    week: int | None = Query(None, ge=1, le=TOTAL_WEEKS),
    db: AsyncSession = Depends(get_async_session),
    user: User = Depends(current_active_user),
):
    """Download a research CSV (one row per student × week) for the
    "研究分析" tab. Separate from /classes/{class_id}/export (monitoring)."""
    _require_research_observer(user)
    class_ids = await _get_allowed_class_ids(db, user)
    if class_id not in class_ids:
        raise HTTPException(status_code=403, detail="Class not assigned")

    class_row = await db.execute(select(ClassRoom).where(ClassRoom.id == class_id))
    classroom = class_row.scalars().first()
    if not classroom:
        raise HTTPException(status_code=404, detail="Class not found")

    overview = await teacher_research_overview(class_id, week, db, user)

    student_ids = [row.student_id for row in overview.student_rows]
    badges_by_student_week: dict[tuple[UUID, int], set[str]] = {}
    if student_ids:
        badge_res = await db.execute(
            select(OridBadgeEvent.user_id, OridBadgeEvent.week, OridBadgeEvent.badge_id).where(
                OridBadgeEvent.user_id.in_(student_ids)
            )
        )
        for uid, evt_week, badge_id in badge_res.all():
            try:
                wk = int(evt_week)
            except (TypeError, ValueError):
                continue
            badges_by_student_week.setdefault((uid, wk), set()).add(str(badge_id))

    def _ordered_badges(badge_ids: set[str]) -> str:
        # Odd-week participation track only in research CSV; synthesis badge
        # intentionally omitted (process badge; see research_design_context).
        order = ["badge_start", "badge_30", "badge_60", "badge_90"]
        return "|".join(b for b in order if b in badge_ids)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "student_id", "student_email", "student_name", "condition", "week", "task_type",
        "word_count", "save_count", "revision_count", "guide_use_count",
        "badge_count", "earned_badges",
    ])
    for row in overview.student_rows:
        writer.writerow([
            str(row.student_id),
            row.student_email,
            row.student_display_name,
            row.condition,
            row.week,
            row.task_type or "",
            row.word_count,
            row.save_count,
            row.revision_count,
            row.guide_use_count,
            row.badge_count,
            _ordered_badges(badges_by_student_week.get((row.student_id, int(row.week)), set())),
        ])

    output.seek(0)
    week_label = str(week) if week is not None else "all"
    filename = f"research_{classroom.name}_week{week_label}.csv"
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv; charset=utf-8-sig",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
