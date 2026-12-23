from app.services.synthesis_essay import (
    KEEP_ESSAY_REPLY,
    cap_synthesis_levels_for_essay,
    essay_support_present,
    withhold_new_synthesis_badges,
)

BOOK1 = {
    "book_title": "阿松爺爺的柿子樹",
    "characters": [
        {"name": "阿松爺爺"},
        {"name": "哎喲奶奶"},
    ],
}

BOOK2 = {
    "book_title": "朱家故事",
    "characters": [
        {"name": "朱先生"},
        {"name": "朱太太"},
        {"name": "小吉"},
        {"name": "小利"},
    ],
}

ZHU_FAMILY_WORDS = (
    "媽媽一個人做家事，爸爸和兩個小孩都不幫忙，還一直催她快一點。"
    "我很難過，因為家人沒有謝謝她。"
    "我明白家人要互相幫忙。"
    "下次吃完飯，我會先把自己的碗拿到水槽洗好。"
)

FULL = (
    "故事裡阿松爺爺不把柿子分給大家，我覺得他很小氣。"
    "我學到不要只想到自己。"
    "下次同學忘記帶彩色筆時，我會先問他需要哪一支，再借給他一起用。"
)
ACTION_ONLY = "以後如果我遇到這樣的事情，我會分享。"
NUMBERED = (
    "①阿松爺爺一直不分享柿子。"
    "②我覺得他很小氣。"
    "③我學到不要獨占。"
    "④下次同學需要幫忙時，我會先問他要不要一起用。"
)
HIGH = {
    "content_integration": 3,
    "coherence": 3,
    "reflection_depth": 3,
    "action_application": 3,
}


def test_full_essay_keeps_passing_levels():
    capped = cap_synthesis_levels_for_essay(HIGH, FULL, BOOK1)
    assert capped == HIGH
    assert essay_support_present(FULL, BOOK1)
    assert withhold_new_synthesis_badges(FULL, "", BOOK1) is False


def test_action_only_rewrite_cannot_keep_high_levels_or_new_badges():
    capped = cap_synthesis_levels_for_essay(HIGH, ACTION_ONLY, BOOK1)
    assert capped["content_integration"] <= 2
    assert capped["coherence"] <= 2
    assert withhold_new_synthesis_badges(ACTION_ONLY, FULL, BOOK1) is True


def test_numbered_blocks_cannot_pass_coherence():
    capped = cap_synthesis_levels_for_essay(HIGH, NUMBERED, BOOK1)
    assert capped["coherence"] <= 2


def test_adding_action_onto_kept_essay_can_earn_a_new_badge():
    before = "故事裡阿松爺爺不把柿子分給大家，我覺得他很小氣。我學到不要只想到自己。"
    assert essay_support_present(before, BOOK1)
    assert withhold_new_synthesis_badges(FULL, before, BOOK1) is False


def test_zhu_essay_with_mama_and_baba_still_counts_as_story():
    capped = cap_synthesis_levels_for_essay(HIGH, ZHU_FAMILY_WORDS, BOOK2)
    assert essay_support_present(ZHU_FAMILY_WORDS, BOOK2)
    assert capped == HIGH
    assert withhold_new_synthesis_badges(ZHU_FAMILY_WORDS, "", BOOK2) is False


def test_mama_wording_does_not_count_as_story_for_book1():
    assert essay_support_present(ZHU_FAMILY_WORDS, BOOK1) is False


def test_keep_essay_reply_asks_to_restore_the_story_in_plain_words():
    assert "一塊" not in KEEP_ESSAY_REPLY
    assert "故事裡發生的事" in KEEP_ESSAY_REPLY
    assert "補回文章裡" in KEEP_ESSAY_REPLY


def test_zhu_action_only_with_mama_still_cannot_earn_new_badges():
    action_only = "下次媽媽在洗碗時，我會先把自己的碗拿到水槽。"
    assert essay_support_present(action_only, BOOK2) is False
    assert withhold_new_synthesis_badges(action_only, ZHU_FAMILY_WORDS, BOOK2) is True
    capped = cap_synthesis_levels_for_essay(HIGH, action_only, BOOK2)
    assert capped["content_integration"] <= 2
    assert capped["coherence"] <= 2


ZHU_DISCOVERED = (
    "故事裡，因為朱先生和兩個兒子太懶惰，所以朱媽媽離開了他們，"
    "他們獨自生活後才發現原來會做家事這麼重要。"
)
ZHU_DISCOVERED_FULL = (
    ZHU_DISCOVERED
    + "我覺得要感恩做家事的人。"
    + "以後媽媽做家事的時候我會去幫她。"
)
ZHU_PLOT_DISCOVERED = (
    "故事中朱先生跟小吉跟小利總是叫朱太太拿早餐。"
    "有一天孩子們放學回來卻發現沒人招呼他們。"
)


def test_zhu_lesson_written_as_discovered_counts_as_insight():
    assert essay_support_present(ZHU_DISCOVERED, BOOK2)
    assert withhold_new_synthesis_badges(ZHU_DISCOVERED, "", BOOK2) is False
    capped = cap_synthesis_levels_for_essay(HIGH, ZHU_DISCOVERED_FULL, BOOK2)
    assert capped["content_integration"] == 3
    assert capped["reflection_depth"] == 3


def test_plot_sentence_with_discovered_does_not_count_as_insight():
    assert essay_support_present(ZHU_PLOT_DISCOVERED, BOOK2) is False
    assert withhold_new_synthesis_badges(ZHU_PLOT_DISCOVERED, "", BOOK2) is True
