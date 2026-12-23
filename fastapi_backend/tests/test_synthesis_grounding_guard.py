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


def _zhu_pack() -> dict:
    from app.routes.orid import BOOK_PACK_BY_WEEK

    return BOOK_PACK_BY_WEEK[5]


def test_synthesis_context_includes_zhu_ending():
    from app.prompts.shared_parts.book_context import build_synthesis_book_context

    block = build_synthesis_book_context(_zhu_pack())
    assert "求求你留下來吧" in block
    assert "修好了車子" in block
    assert "幫忙洗碗盤" in block


def test_grounding_checker_sees_zhu_ending():
    from app.prompts.builders.checker import build_book_grounding_checker_prompts

    system_prompt, _user = build_book_grounding_checker_prompts(
        student_text="媽媽也很快樂，她幫忙修好了車子。",
        book_pack=_zhu_pack(),
        stage="ALL",
    )
    assert "修好了車子" in system_prompt
    assert "求求你留下來吧" in system_prompt


def test_short_zhu_book_line_is_not_a_mismatch():
    pack = _zhu_pack()
    quote = "求求你留下來吧！"
    draft = "朱先生跟他的兒子說：「求求你留下來吧！」我覺得要互相幫忙。"
    assert synthesis_mismatch_quote_is_book_supported(quote, draft, pack) is True
    assert clear_synthesis_mismatch_quote_if_book_supported(quote, draft, pack) == ""


def test_zhu_car_repair_line_is_not_a_mismatch():
    pack = _zhu_pack()
    quote = "她幫忙修好了車子"
    draft = "媽媽也很快樂，她幫忙修好了車子。我以後會幫忙洗碗。"
    assert clear_synthesis_mismatch_quote_if_book_supported(quote, draft, pack) == ""


def test_wrong_zhu_child_name_stays_a_mismatch():
    pack = _zhu_pack()
    quote = "小雞和小弟"
    draft = "朱先生的兩個兒子小雞和小弟都不做家事。我覺得不公平。以後我會洗碗。"
    assert clear_synthesis_mismatch_quote_if_book_supported(quote, draft, pack) == quote


def test_student_home_example_is_not_a_book_mismatch():
    pack = _zhu_pack()
    quote = "大家一回到家就把書包亂丟，媽媽就自己去做家事"
    draft = quote + "。我覺得要一起幫忙。以後我會先把書包放好。"
    assert clear_synthesis_mismatch_quote_if_book_supported(quote, draft, pack) == ""


def test_backpack_life_example_without_chore_words_is_not_a_book_mismatch():
    pack = _zhu_pack()
    quote = "大家一回到家就把書包亂丟"
    draft = quote + "。我覺得要一起幫忙。以後我會先把書包放好。"
    assert clear_synthesis_mismatch_quote_if_book_supported(quote, draft, pack) == ""


def test_zhu_stay_paraphrase_is_not_a_mismatch():
    pack = _zhu_pack()
    quote = "朱太太還是把他們留了下來"
    draft = quote + "。我覺得家人要互相幫忙。以後我會洗碗。"
    assert clear_synthesis_mismatch_quote_if_book_supported(quote, draft, pack) == ""


def test_false_car_mismatch_reply_is_removed():
    from app.content.synthesis_rubric import drop_false_synthesis_mismatch_reply

    reply = (
        "你已經做到：\n你寫到大家一起做家事很開心。\n\n"
        "再想一想：\n「她幫忙修好車子」這一句和故事對不上。\n\n"
        "可以這樣修改：\n請用自己的話改寫這一句。"
    )
    draft = "他們發現大家一起動手做家事真開心。她幫忙修好車子。以後我會幫忙用好早飯。"
    cleaned = drop_false_synthesis_mismatch_reply(
        reply, draft, _zhu_pack(), "coherence"
    )
    assert "對不上" not in cleaned
    assert "修好車子" not in cleaned or "再想一想" in cleaned


def test_real_name_mismatch_reply_is_kept():
    from app.content.synthesis_rubric import drop_false_synthesis_mismatch_reply

    reply = (
        "你已經做到：\n你寫出兩個兒子都不做家事。\n\n"
        "再想一想：\n「小雞和小弟」和故事裡的人物對不上。\n\n"
        "可以這樣修改：\n故事裡兩個兒子叫什麼名字？"
    )
    draft = "朱先生的兩個兒子小雞和小弟都不做家事。我覺得不公平。以後我會洗碗。"
    kept = drop_false_synthesis_mismatch_reply(
        reply, draft, _zhu_pack(), "content_integration"
    )
    assert kept == reply
