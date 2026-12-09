"""D action gate: judge full action clause; quote must not mid-cut."""
from app.services.action_pass import (
    _quote_for_gap,
    action_level3_gap,
    experimental_action_override,
)

# Real Dec-3 drafts that were false-rejected with mid-cut quotes.
_DEC3_MATH = "如果有人需要我幫忙教他數學，我會立刻走過去教他數學"
_DEC3_MATH_LONG = (
    "以後如果我遇到有人不會的數學題目我可以做的一件小事是："
    "我會先教他題目的意思然後去教他數學"
)
_DEC3_FOLD = "以後如果我遇到爸爸媽媽要幫忙折衣服我會努力折衣服"
_DEC3_FOLD_PASTED = (
    "阿松爺爺他不給他們柿子他還故意炫耀我覺得阿松爺爺很自私，"
    "因為他不分給大家吃柿子。生氣 這個故事讓我學到不要小氣 "
    "以後如果我遇到有人需要幫忙，我會大方 幫他折衣服"
)
_DEC3_ASK_HELP = "有人需要幫忙時，我會先問他怎麼了然後我在幫他"


def test_dec3_concrete_actions_pass_level3_gap():
    for text in (
        _DEC3_MATH,
        _DEC3_MATH_LONG,
        _DEC3_FOLD,
        _DEC3_FOLD_PASTED,
        _DEC3_ASK_HELP,
    ):
        assert action_level3_gap(text) is None, text


def test_quote_includes_full_action_not_mid_cut():
    q = _quote_for_gap(_DEC3_MATH)
    assert "走過去教他數學" in q
    assert not q.endswith("我會立刻")

    q2 = _quote_for_gap(_DEC3_MATH_LONG)
    assert "教他數學" in q2
    assert "題目的意思" in q2

    q3 = _quote_for_gap(_DEC3_FOLD_PASTED)
    assert "折衣服" in q3
    assert not q3.startswith("阿松爺爺")


def test_override_passes_dec3_math_without_那一步_loop():
    ok, missing, suggestions, meta = experimental_action_override(
        stage="D",
        student_text=_DEC3_MATH,
        book_pack={"d_action_markers": ["分享", "分給", "一起", "借"]},
        ok=True,
        missing=[],
        suggestions=[],
        rubric_meta={"rubric_level_estimate": {"D1": "3 達標"}},
        keep_model_sentences=True,
    )
    assert ok is True
    assert missing == suggestions == []
    assert "action_level3_guard" not in meta


def test_override_gap_quote_keeps_full_action_clause():
    # Intentionally vague so override builds a quoted gap card.
    ok, missing, suggestions, _meta = experimental_action_override(
        stage="D",
        student_text="以後如果遇到家人需要幫忙，我會多主動一點。",
        book_pack=None,
        ok=True,
        missing=[],
        suggestions=[],
        rubric_meta={},
        keep_model_sentences=False,
    )
    assert ok is False
    assert missing
    assert "我會多主動一點" in missing[0]
    # Must not look like the old fixed 18-char mid-cut quote.
    assert "「我會多主動一點」" in missing[0] or missing[0].count("我會多主動一點") == 1
    assert suggestions and suggestions[0].endswith("？")


def test_long_action_clause_beyond_old_60_char_window_still_judged():
    # Verb sits past the old 60-char _self_clause window.
    filler = "先把題目從頭到尾慢慢念一遍再想一想哪裡不會然後" * 3
    text = f"下次同學問我數學時，我會{filler}走過去教他。"
    assert len(f"我會{filler}") > 60
    assert action_level3_gap(text) is None
    assert "走過去教他" in _quote_for_gap(text)
