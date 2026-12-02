import json

from app.routes.teacher import (
    _count_completed_stages,
    _expected_progress_units,
    _extract_submission_research_fields,
    _stages_with_draft,
    _teacher_display_stage,
)


def test_empty_drafts_are_not_started() -> None:
    assert _teacher_display_stage(stages_with_draft=[]) == "NOT_STARTED"
    assert _teacher_display_stage(stages_with_draft=None) == "NOT_STARTED"


def test_furthest_stage_with_text_wins() -> None:
    assert _teacher_display_stage(stages_with_draft=["O"]) == "O"
    assert _teacher_display_stage(stages_with_draft=["O", "R"]) == "R"
    assert _teacher_display_stage(stages_with_draft=["O", "R", "I", "D"]) == "D"


def test_only_later_stage_written_still_shows_that_stage() -> None:
    assert _teacher_display_stage(stages_with_draft=["I"]) == "I"
    assert _teacher_display_stage(stages_with_draft=["R", "I"]) == "I"


def test_ignores_unknown_stage_keys() -> None:
    assert _teacher_display_stage(stages_with_draft=["X", "O"]) == "O"


def test_synthesis_week_display_stage() -> None:
    assert _teacher_display_stage(stages_with_draft=[], week=3) == "NOT_STARTED"
    assert _teacher_display_stage(stages_with_draft=["SYNTHESIS"], week=3) == "SYNTHESIS"


def test_expected_units_by_week() -> None:
    assert _expected_progress_units(1) == 2
    assert _expected_progress_units(2) == 2
    assert _expected_progress_units(3) == 1
    assert _expected_progress_units(4) == 4
    assert _expected_progress_units(0) == 4  # demo: all ORID stages


def test_count_completed_stages_week1_only_or() -> None:
    content = json.dumps(
        {
            "stages": {
                "O": {"d1": "觀察"},
                "R": {"d1": "感受"},
                "I": {"d1": "不應計入週1"},
                "D": {"d1": ""},
            }
        },
        ensure_ascii=False,
    )
    assert _count_completed_stages(content, 1) == 2
    assert _stages_with_draft(content, 1) == ["O", "R"]


def test_count_completed_stages_synthesis() -> None:
    empty = json.dumps({"stages": {"O": {"d1": "x"}}, "synthesis_draft": ""})
    filled = json.dumps({"stages": {}, "synthesis_draft": "整合一段"})
    assert _count_completed_stages(empty, 3) == 0
    assert _count_completed_stages(filled, 3) == 1
    assert _stages_with_draft(filled, 3) == ["SYNTHESIS"]


def test_extract_submission_research_fields_exports_text_and_rubric_meta() -> None:
    content = json.dumps(
        {
            "schema": "orid_writing_v1",
            "stages": {
                "O": {
                    "d1": "阿松爺爺一開始不分享柿子。",
                    "feedback": {
                        "d1": {
                            "ok": True,
                            "meta": {
                                "rubric_focus": "O1",
                                "rubric_level_estimate": "3 達標",
                            },
                        }
                    },
                },
                "R": {"d1": "我覺得難過。"},
            },
        },
        ensure_ascii=False,
    )

    fields = _extract_submission_research_fields(content)

    assert fields["O_text"] == "阿松爺爺一開始不分享柿子。"
    assert fields["O_feedback_ok"] == "true"
    assert fields["O_rubric_focus"] == "O1"
    assert fields["O_rubric_level_estimate"] == "3 達標"
    assert fields["R_text"] == "我覺得難過。"
    assert fields["R_feedback_ok"] == ""
