"""Synthesis grounding: do not treat in-book verbatim spans as mismatches."""

from app.prompts.builders.coach_chat import build_synthesis_coach_system_prompt
from app.prompts.policy.grounding import (
    clear_synthesis_mismatch_quote_if_book_supported,
    synthesis_mismatch_quote_is_book_supported,
)
from app.prompts.shared_parts.book_context import build_book_context_block


def _book1_pack() -> dict:
    return {
        "schema": "book_pack_v1",
        "book_title": "阿松爺爺的柿子樹",
        "characters": [{"name": "阿松爺爺", "role": "主角"}],
        "key_events": [
            "阿松爺爺把柿子藏進倉庫。",
            "哎喲奶奶和孩子們用樹枝烤麵包。",
        ],
        "story_excerpts": [
            "隔天，隔壁飄來一陣香味。他們把麵粉糰串在樹枝前端，就地生火烤麵包。",
            "哎喲奶奶和小朋友們抱著樹枝回去了。怎麼又這樣了呢？阿松爺爺非常納悶。",
            "他們和哎喲奶奶在一起玩著葉子。好想再做一條綠葉子項鍊喔！",
        ],
    }


def test_book_supported_verbatim_quote_is_cleared():
    pack = _book1_pack()
    quote = "哎喲奶奶和小朋友們抱著樹枝回去了"
    assert synthesis_mismatch_quote_is_book_supported(quote, quote, pack) is True
    assert clear_synthesis_mismatch_quote_if_book_supported(quote, quote, pack) == ""


def test_wrong_food_mismatch_quote_is_kept():
    pack = _book1_pack()
    quote = "阿松爺爺把地瓜分給大家"
    draft = quote + "，我學到要分享。"
    assert synthesis_mismatch_quote_is_book_supported(quote, draft, pack) is False
    assert clear_synthesis_mismatch_quote_if_book_supported(quote, draft, pack) == quote


def test_synthesis_book_context_includes_excerpts_when_requested():
    pack = _book1_pack()
    block = build_book_context_block(pack, max_events=8, max_excerpts=10, max_chars=3200)
    assert "烤麵包" in block
    assert "抱著樹枝回去" in block


def test_synthesis_prompt_includes_grounding_guard_and_excerpts():
    pack = _book1_pack()
    prompt = build_synthesis_coach_system_prompt(
        book_context=build_book_context_block(
            pack, max_events=8, max_excerpts=10, max_chars=3200
        ),
        week1_orid_lines={"O": "他把柿子藏起來", "R": "", "I": "", "D": ""},
        source_weeks=(1, 2),
        student_text="哎喲奶奶和小朋友們抱著樹枝回去了。我覺得他很小氣。",
    )
    assert "禁止說對不上" in prompt or "禁止誤殺書中原文" in prompt
    assert "烤麵包" in prompt
    assert "【教材核對結果】" not in prompt
