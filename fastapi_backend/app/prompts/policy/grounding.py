from __future__ import annotations

from typing import Any, Optional
import re


_ATTACK_PATTERNS = [
    r"(你|妳|他|她|你們|妳們)\s*(是|很|超|真|也太)?\s*[^ \n]{0,4}(笨|蠢|爛|噁|討厭|白痴|白癡|智障|低能|廢物)",
    r"(你|妳|他|她)\s*(去|給我去)\s*(死|滾)",
]
_PROFANITY_MIN = [
    "幹", "靠北", "操", "媽的", "他媽", "白痴", "白癡", "智障", "廢物", "去死",
]
_DAILY_LIFE_KEYWORDS = [
    "今天", "昨天", "明天", "早餐", "午餐", "晚餐", "便當", "飲料", "咖啡", "手機", "遊戲",
    "睡覺", "起床", "上課", "下課", "回家", "逛街", "天氣", "考試", "排骨", "雞排", "奶茶",
    "ktv", "唱歌", "夜店", "酒吧", "球賽", "nba", "wnba", "演唱會", "打電動",
]
_STORY_CUE_KEYWORDS = [
    "故事", "書裡", "一開始", "後來", "接著", "最後", "改變", "分享", "柿子", "種子",
    "爺爺", "奶奶", "孩子", "小朋友", "大家一起", "不想分", "提醒", "誤會",
]
_COMMON_STORY_ANCHORS = {
    "故事", "書裡", "阿松", "爺爺", "奶奶", "小朋友", "孩子", "柿子", "樹", "分享", "最後",
}
# Use only high-confidence nouns for deterministic corrections. Chinese has no
# word boundaries, so taking arbitrary characters after「吃／拿／用」can turn
# valid text such as「用柿子蒂和小朋友」into the fake noun「柿子蒂和」.
_HIGH_CONFIDENCE_CONCRETE_NOUNS: tuple[str, ...] = (
    "地瓜", "番薯", "蕃薯", "馬鈴薯", "葡萄", "香蕉", "蘋果", "西瓜", "橘子",
    "柳丁", "糖果", "巧克力", "蛋糕", "籃球", "足球", "電動",
)
_CONCRETE_NOUN_ACTION_RE = re.compile(
    r"(?:吃|拿|用|要|給|送|帶|買|種)(?:了|著|着)?(?:一|個|顆|颗|片|根|些|份)?$"
)
_ABSURD_MISMATCH_KEYWORDS = [
    "火箭", "外星人", "魔法", "飛船", "超能力", "機器人", "總統", "炸彈", "核彈", "穿越",
]
_UNSUPPORTED_EVENT_KEYWORDS = [
    "過世",
    "去世",
    "死亡",
    "死掉",
    "死了",
    "生病",
    "住院",
    "車禍",
    "結婚",
    "離婚",
    "搬家",
    "旅行",
]
_ACTION_EVENT_KEYWORDS = [
    "打",
    "揍",
    "毆",
    "踢",
    "砍",
    "殺",
    "欺負",
    "霸凌",
    "吃",
    "咬",
]
_ACTION_EVENT_VERB_RE = r"(?:打|揍|毆|踢|砍|殺|欺負|霸凌|吃|咬)"
_PERSON_TARGET_TERMS: tuple[str, ...] = (
    "其他動物", "爺爺", "奶奶", "叔叔", "阿姨", "小朋友", "孩子", "同學", "朋友",
    "爸爸", "媽媽", "先生", "太太", "獅子", "動物",
)
# Verb + nearby object that is already in the book → treat as paraphrase, not fabrication.
_BOOK_ACTION_PARAPHRASE_ALLOW: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("砍", ("樹", "柿子樹", "樹樁", "樹椿", "光光", "砍掉", "砍光")),
    ("吃", ("柿子", "大口", "面前", "甜柿")),
)
_LATIN_HALLUC_ALLOWLIST = frozenset(
    {
        "orid",
        "nba",
        "wnba",
        "ktv",
        "www",
        "com",
        "pdf",
        "url",
        "app",
        "gpt",
    }
)
_STRONG_STORY_SURFACE_CUES = (
    "看到",
    "聽見",
    "聽到",
    "書裡",
    "書中",
    "故事",
    "一開始",
    "後來",
    "接著",
    "最後",
)


def looks_unsafe_by_structure(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False
    t_nospace = re.sub(r"\s+", "", t)
    for p in _ATTACK_PATTERNS:
        if re.search(p, t_nospace):
            return True
    for w in _PROFANITY_MIN:
        if w in t_nospace:
            return True
    return False


def normalize_match_text(text: str) -> str:
    t = re.sub(r"[\s「」『』\"'，。！？：；、（）()\[\]{}、]+", "", (text or "").strip())
    return (
        t.replace("\u4f54", "\u5360")
        .replace("哎唷", "哎喲")
        .replace("樹椿", "樹樁")
    )


def extract_book_terms(book_pack: Optional[dict[str, Any]]) -> set[str]:
    terms: set[str] = set()
    if not isinstance(book_pack, dict):
        return terms

    def add_term(value: Any) -> None:
        s = str(value or "").strip()
        if not s:
            return
        s_clean = normalize_match_text(s)
        if 2 <= len(s_clean) <= 10:
            terms.add(s_clean)
        for token in re.findall(r"[一-龥A-Za-z]{2,8}", s):
            token = normalize_match_text(token)
            if 2 <= len(token) <= 8:
                terms.add(token)

    add_term(book_pack.get("book_title") or "")
    for item in (book_pack.get("core_theme") or [])[:6]:
        add_term(item)
    for item in (book_pack.get("setting") or [])[:6]:
        add_term(item)
    for item in (book_pack.get("key_events") or [])[:8]:
        add_term(item)
    for item in (book_pack.get("characters") or [])[:8]:
        if isinstance(item, dict):
            add_term(item.get("name") or "")
            add_term(item.get("role") or "")
        else:
            add_term(item)

    terms.update(_STORY_CUE_KEYWORDS)
    return {x for x in terms if x}


def looks_story_related_to_book(student_text: str, book_pack: Optional[dict[str, Any]]) -> bool:
    text_norm = normalize_match_text(student_text)
    if not text_norm:
        return False

    book_terms = extract_book_terms(book_pack)
    if any(term and term in text_norm for term in book_terms):
        return True

    if any(k in text_norm for k in _STORY_CUE_KEYWORDS):
        return True

    opinion_like_patterns = [
        r"(他|她|他們|大家).{0,4}(很|太|不|有)",
        r"這樣.{0,4}(很|不)",
        r"(改變|分享|提醒|誤會|一起)",
    ]
    return any(re.search(p, text_norm) for p in opinion_like_patterns)


def looks_obviously_offtopic(student_text: str, book_pack: Optional[dict[str, Any]]) -> bool:
    text_norm = normalize_match_text(student_text)
    if not text_norm:
        return False
    if looks_story_related_to_book(student_text, book_pack):
        return False

    if text_norm.startswith("我今天") or text_norm.startswith("我昨天") or text_norm.startswith("我剛剛"):
        return True

    if any(k in text_norm for k in _DAILY_LIFE_KEYWORDS):
        return True

    if re.fullmatch(r"[A-Za-z0-9_]{2,40}", text_norm):
        return True

    if re.search(r"(唱歌|去唱|ktv|nba|wnba|夜店|酒吧)", text_norm, flags=re.IGNORECASE):
        return True

    if (not re.search(r"[一-龥]", student_text or "")) and re.fullmatch(r"[A-Za-z0-9_\-\+\=\.\, ]{4,60}", student_text.strip()):
        return True

    daily_patterns = [
        r"我(要|想|去|在).{0,8}(吃|買|玩|睡|上課|下課|回家)",
        r"(午餐|早餐|晚餐|便當|手機|遊戲|天氣)",
    ]
    return any(re.search(p, text_norm) for p in daily_patterns)


def extract_story_reference_blob(book_pack: Optional[dict[str, Any]]) -> str:
    if not isinstance(book_pack, dict):
        return ""
    parts: list[str] = []
    for x in (book_pack.get("key_events") or [])[:20]:
        s = str(x or "").strip()
        if s:
            parts.append(s)
    for x in (book_pack.get("story_excerpts") or [])[:20]:
        s = str(x or "").strip()
        if s:
            parts.append(s)
    for x in (book_pack.get("illustration_notes") or [])[:10]:
        s = str(x or "").strip()
        if s:
            parts.append(s)
    for x in (book_pack.get("core_theme") or [])[:20]:
        s = str(x or "").strip()
        if s:
            parts.append(s)
    for x in (book_pack.get("setting") or [])[:12]:
        s = str(x or "").strip()
        if s:
            parts.append(s)
    t = (book_pack.get("book_title") or "")
    if str(t).strip():
        parts.append(str(t).strip())
    for item in (book_pack.get("characters") or [])[:12]:
        if isinstance(item, dict):
            for k in ("name", "role"):
                s = str(item.get(k) or "").strip()
                if s:
                    parts.append(s)
        else:
            s = str(item or "").strip()
            if s:
                parts.append(s)
    return normalize_match_text(" ".join(parts))


def strip_story_framing_for_grounding(text: str) -> str:
    """
    Remove common student framing words before grounding token checks.
    Otherwise "故事裡先發生了爺爺..." gets greedily tokenized into unsupported
    chunks like "故事裡先發".
    """
    t = normalize_match_text(text)
    prefixes = (
        "故事裡先發生了",
        "故事裡先發生",
        "故事先發生了",
        "故事先發生",
        "書裡先發生了",
        "書裡先發生",
        "書中先發生了",
        "書中先發生",
        "先發生了",
        "先發生",
        "一開始",
        "後來",
        "接著",
        "最後",
        "然後",
    )
    changed = True
    while changed:
        changed = False
        for p in prefixes:
            if t.startswith(p):
                t = t[len(p) :]
                changed = True
    return t


def _has_unsupported_person_target(span: str, verb: str, reference_blob: str) -> bool:
    """Catch a harmful/consuming verb aimed at a person absent from the material."""
    s = normalize_match_text(span)
    if verb not in s:
        return False
    suffix = s.split(verb, 1)[1]
    target = next((term for term in _PERSON_TARGET_TERMS if suffix.startswith(term)), "")
    return bool(target and f"{verb}{target}" not in reference_blob)


def _action_span_supported_by_book(span: str, verb: str, reference_blob: str) -> bool:
    """True when the action span is literally in the book or a known in-book paraphrase."""
    s = normalize_match_text(span)
    if not s or not reference_blob:
        return False
    if s in reference_blob:
        return True
    # A person immediately after a harmful/consuming verb is the target, not
    # merely a nearby story character. Require that whole relation to appear
    # in the material; do not approve it from fragments such as「爺爺吃」.
    if verb in {"打", "揍", "毆", "踢", "殺", "欺負", "霸凌", "吃", "咬"} and (
        _has_unsupported_person_target(s, verb, reference_blob)
    ):
        return False
    # Expanding windows around the verb: 「砍樹」「大口吃」等原文片段
    m = re.search(re.escape(verb), s)
    if m:
        i = m.start()
        vlen = len(verb)
        for left in range(0, 5):
            for right in range(0, 5):
                frag = s[max(0, i - left) : min(len(s), i + vlen + right)]
                if len(frag) >= 2 and frag in reference_blob:
                    return True
    # Semantic paraphrase allowlist (e.g. 樹都砍光光 ≈ 砍樹)
    for allow_verb, cues in _BOOK_ACTION_PARAPHRASE_ALLOW:
        if verb != allow_verb:
            continue
        if allow_verb not in reference_blob:
            continue
        if any(c in s for c in cues) and any(
            c in reference_blob for c in cues if c not in ("光光", "砍掉", "砍光", "大口", "面前")
        ):
            return True
        # 砍 + 樹* : book has 砍 and 樹
        if allow_verb == "砍" and ("樹" in s) and ("樹" in reference_blob):
            return True
        if allow_verb == "吃" and ("柿子" in s or "大口" in s) and (
            "柿子" in reference_blob or "大口吃" in reference_blob or "吃" in reference_blob
        ):
            return True
    return False


def _has_unsupported_event_keyword(text_norm: str, reference_blob: str) -> bool:
    if not text_norm or not reference_blob:
        return False
    for kw in _UNSUPPORTED_EVENT_KEYWORDS:
        k = normalize_match_text(kw)
        if k and k in text_norm and k not in reference_blob:
            return True
    return False


def _has_unsupported_action_event_claim(text_norm: str, reference_blob: str) -> bool:
    if not text_norm or not reference_blob:
        return False
    spans = re.findall(rf"[一-龥]{{0,4}}{_ACTION_EVENT_VERB_RE}[一-龥]{{0,4}}", text_norm)
    for sp in spans:
        s = normalize_match_text(sp)
        if len(s) < 3:
            continue
        m = re.search(_ACTION_EVENT_VERB_RE, s)
        if not m:
            continue
        verb = m.group(0)
        if _action_span_supported_by_book(s, verb, reference_blob):
            continue
        if _has_unsupported_person_target(s, verb, reference_blob):
            return True
        if any(k in s for k in _ACTION_EVENT_KEYWORDS):
            i = m.start()
            left = s[max(0, i - 2) : i + 1]
            right = s[i : min(len(s), i + 3)]
            if left and right and left not in reference_blob and right not in reference_blob:
                return True
    return False


def extract_unsupported_action_phrase(
    student_text: str, book_pack: Optional[dict[str, Any]]
) -> str:
    """Return a short fabricated action phrase (e.g. 爺爺打奶奶) for student-facing feedback."""
    reference_blob = extract_story_reference_blob(book_pack)
    if not reference_blob:
        return ""
    text_norm = normalize_match_text(student_text)
    spans = re.findall(rf"[一-龥]{{0,4}}{_ACTION_EVENT_VERB_RE}[一-龥]{{0,4}}", text_norm)
    for sp in spans:
        s = normalize_match_text(sp)
        if len(s) < 3:
            continue
        m = re.search(_ACTION_EVENT_VERB_RE, s)
        if not m:
            continue
        verb = m.group(0)
        if _action_span_supported_by_book(s, verb, reference_blob):
            continue
        if _has_unsupported_person_target(s, verb, reference_blob):
            phrase = re.sub(r"^(因為|所以|為了)", "", sp).strip() or sp.strip()
            return phrase
        i = m.start()
        left = s[max(0, i - 2) : i + 1]
        right = s[i : min(len(s), i + 3)]
        if left and right and left not in reference_blob and right not in reference_blob:
            phrase = re.sub(r"^(因為|所以|為了)", "", sp).strip() or sp.strip()
            return phrase
    return ""


def concrete_mismatch_sentence(
    student_text: str, book_pack: Optional[dict[str, Any]]
) -> str:
    """Return the student's own sentence that names a thing the book does not have."""
    reference_blob = extract_story_reference_blob(book_pack)
    if not reference_blob:
        return ""
    reference = normalize_match_text(reference_blob)
    text = (student_text or "").strip()
    for noun in _HIGH_CONFIDENCE_CONCRETE_NOUNS:
        noun_norm = normalize_match_text(noun)
        if not noun_norm or noun_norm in reference or noun not in text:
            continue
        idx = text.find(noun)
        start = 0
        for sep in "。！？\n":
            pos = text.rfind(sep, 0, idx)
            if pos + 1 > start:
                start = pos + 1
        end = len(text)
        for sep in "。！？\n":
            pos = text.find(sep, idx)
            if 0 <= pos < end:
                end = pos
        sentence = text[start:end].strip(" ，,")
        return sentence or noun
    for match in re.finditer(r"把([^，。！？\n把]{1,8}?)(?:分給|送給|給)", text):
        obj = match.group(1).strip()
        obj_norm = normalize_match_text(obj)
        if len(obj_norm) < 2 or obj_norm in {"東西", "這個", "那個", "一些", "什麼"}:
            continue
        if obj_norm in reference or any(
            obj_norm[i : i + 2] in reference for i in range(len(obj_norm) - 1)
        ):
            continue
        idx = match.start()
        start = 0
        for sep in "。！？\n":
            pos = text.rfind(sep, 0, idx)
            if pos + 1 > start:
                start = pos + 1
        end = len(text)
        for sep in "。！？\n":
            pos = text.find(sep, idx)
            if 0 <= pos < end:
                end = pos
        sentence = text[start:end].strip(" ，,")
        if any(mark in sentence for mark in ("下次", "以後", "我也會", "我想", "我要", "我會")):
            continue
        return sentence or obj
    return ""


def first_concrete_mismatch_sentence(
    student_text: str, *book_packs: Optional[dict[str, Any]]
) -> str:
    """Try each book pack until one shows the student named something it does not contain."""
    for pack in book_packs:
        sentence = concrete_mismatch_sentence(student_text, pack)
        if sentence:
            return sentence
    return ""


def _longest_common_run(left: str, right: str) -> int:
    best = 0
    prev = [0] * (len(right) + 1)
    for char in left:
        cur = [0]
        for j, other in enumerate(right):
            if char == other:
                val = prev[j] + 1
                cur.append(val)
                if val > best:
                    best = val
            else:
                cur.append(0)
        prev = cur
    return best


def align_grounding_span(student_text: str, span: str) -> str:
    """Return the student's own words for a contradicted quote, even if the checker paraphrased it."""
    text = (student_text or "").strip()
    quote = (span or "").strip().strip("「」\"' ")
    if not text or not quote:
        return ""
    if quote in text:
        return quote
    compact_quote = re.sub(r"\s+", "", quote)
    compact_text = re.sub(r"\s+", "", text)
    if compact_quote and compact_quote in compact_text:
        start = compact_text.find(compact_quote)
        # Map the compact slice back onto the original text.
        visible = 0
        origin = 0
        while origin < len(text) and visible < start:
            if not text[origin].isspace():
                visible += 1
            origin += 1
        end_origin = origin
        taken = 0
        while end_origin < len(text) and taken < len(compact_quote):
            if not text[end_origin].isspace():
                taken += 1
            end_origin += 1
        mapped = text[origin:end_origin].strip()
        if mapped:
            return mapped
    best = ""
    best_score = 0
    for sentence in re.split(r"[。！？\n]", text):
        sentence = sentence.strip(" ，,")
        if len(sentence) < 2:
            continue
        score = _longest_common_run(sentence, quote)
        if score > best_score:
            best_score = score
            best = sentence
    if best and best_score >= 4:
        return best
    return ""


def extract_wrong_concrete_noun(
    student_text: str, book_pack: Optional[dict[str, Any]]
) -> str:
    """Return a high-confidence wrong noun without inventing Chinese word boundaries."""
    reference_blob = extract_story_reference_blob(book_pack)
    if not reference_blob:
        return ""
    text_norm = normalize_match_text(student_text)
    for noun in _HIGH_CONFIDENCE_CONCRETE_NOUNS:
        noun_norm = normalize_match_text(noun)
        if not noun_norm or noun_norm in reference_blob:
            continue
        start = text_norm.find(noun_norm)
        while start >= 0:
            prefix = text_norm[max(0, start - 6) : start]
            if _CONCRETE_NOUN_ACTION_RE.search(prefix):
                return noun
            start = text_norm.find(noun_norm, start + len(noun_norm))
    return ""


def book_contrast_noun_for(
    wrong_noun: str, book_pack: Optional[dict[str, Any]]
) -> str:
    """Pick a book-supported noun to contrast with a wrong student noun (e.g. 柿子 vs 地瓜)."""
    reference_blob = extract_story_reference_blob(book_pack)
    wrong = normalize_match_text(wrong_noun or "")
    if not wrong or not reference_blob:
        return ""

    char_terms: set[str] = set()
    skip_aliases = {"爺爺", "奶奶", "孩子", "小朋友", "大家", "一起", "阿松"}
    if isinstance(book_pack, dict):
        for item in book_pack.get("characters") or []:
            if isinstance(item, dict):
                name = normalize_match_text(str(item.get("name") or ""))
                if name:
                    char_terms.add(name)

    def _usable(term: str, *, allow_story_anchors: bool = False) -> bool:
        anchor_block = set() if allow_story_anchors else _COMMON_STORY_ANCHORS
        return (
            2 <= len(term) <= 3
            and term != wrong
            and term in reference_blob
            and term not in anchor_block
            and term not in char_terms
            and term not in skip_aliases
            and wrong not in term
            and not any(cn == term or (len(cn) >= 3 and cn in term) for cn in char_terms)
        )

    title_theme_candidates: list[str] = []
    if isinstance(book_pack, dict):
        title = normalize_match_text(str(book_pack.get("book_title") or ""))
        title_focus = title.split("的")[-1] if "的" in title else title
        if len(title_focus) < 2:
            title_focus = title
        for cand in re.findall(r"[一-龥]{2}", title_focus):
            if _usable(cand, allow_story_anchors=True):
                title_theme_candidates.append(cand)

    if title_theme_candidates:
        uniq = list(dict.fromkeys(title_theme_candidates))
        uniq.sort(key=lambda t: (reference_blob.count(t), -len(t)), reverse=True)
        return uniq[0]

    book_terms = extract_book_terms(book_pack)
    contras = [t for t in book_terms if _usable(t)]
    if not contras:
        return ""
    contras.sort(key=lambda t: (reference_blob.count(t), -len(t)), reverse=True)
    return contras[0]


def _cjk_token_grounded_in_reference(token: str, reference_blob: str) -> bool:
    t = (token or "").strip()
    if not t or not reference_blob:
        return False
    if t in reference_blob:
        return True
    if len(t) < 2:
        return t in reference_blob
    bigrams = [t[i : i + 2] for i in range(len(t) - 1)]
    hits = sum(1 for g in bigrams if g in reference_blob)
    if hits == 0:
        return False
    return (hits / len(bigrams)) >= 0.25


def _extract_cjk_tokens(text: str) -> list[str]:
    raw = re.findall(r"[一-龥]{2,5}", normalize_match_text(text))
    seen: set[str] = set()
    out: list[str] = []
    for t in raw:
        if t in seen:
            continue
        seen.add(t)
        out.append(t)
    return out


def looks_likely_latin_hallucination(
    student_text: str, book_pack: Optional[dict[str, Any]]
) -> bool:
    s = (student_text or "").strip()
    if not s or not isinstance(book_pack, dict):
        return False
    if not re.search(r"[A-Za-z]{3,}", s):
        return False
    reference_blob = extract_story_reference_blob(book_pack)
    if not reference_blob:
        return False
    blob_lower = reference_blob.lower()
    blob_compact = normalize_match_text(reference_blob).lower()
    for m in re.finditer(r"[A-Za-z]{3,}", s):
        w = m.group(0).lower()
        if w in _LATIN_HALLUC_ALLOWLIST:
            continue
        if w in blob_lower or w in blob_compact:
            continue
        return True
    return False


def looks_likely_factual_mismatch(student_text: str, book_pack: Optional[dict[str, Any]]) -> bool:
    text = (student_text or "").strip()
    if len(text) < 4:
        return False
    if not looks_story_related_to_book(text, book_pack):
        return False
    if looks_obviously_offtopic(text, book_pack):
        return False

    text_norm = normalize_match_text(text)
    if any(k in text_norm for k in _ABSURD_MISMATCH_KEYWORDS):
        return True

    reference_blob = extract_story_reference_blob(book_pack)
    if not reference_blob:
        return False
    if _has_unsupported_event_keyword(text_norm, reference_blob):
        return True
    if _has_unsupported_action_event_claim(text_norm, reference_blob):
        return True

    tokens = _extract_cjk_tokens(text)
    if not tokens:
        return False
    content_tokens = [t for t in tokens if t not in _COMMON_STORY_ANCHORS]
    if not content_tokens:
        return False

    matched = [t for t in content_tokens if _cjk_token_grounded_in_reference(t, reference_blob)]
    if matched:
        return False
    return len(content_tokens) >= 2


def _has_strong_story_surface_cues(text: str) -> bool:
    t = normalize_match_text(text)
    return any(c in t for c in _STRONG_STORY_SURFACE_CUES)


def _eligible_for_grounding_overlap_check(
    student_text: str, book_pack: Optional[dict[str, Any]]
) -> bool:
    if looks_story_related_to_book(student_text, book_pack):
        return True
    return _has_strong_story_surface_cues(student_text)


def _split_story_grounding_clauses(text: str) -> list[str]:
    raw = (text or "").strip()
    if not raw:
        return []
    marked = re.sub(
        r"(?<![。！？；\n])，(?=然後|接著|另外|結果)",
        "。",
        raw,
    )
    parts = re.split(r"[。！？；\n]+", marked)
    return [p.strip() for p in parts if p.strip()]


def _clause_looks_ungrounded_vs_reference(clause: str, reference_blob: str) -> bool:
    c = (clause or "").strip()
    if len(c) < 3:
        return False
    c_norm = strip_story_framing_for_grounding(c)
    if _has_unsupported_event_keyword(c_norm, reference_blob):
        return True
    if _has_unsupported_action_event_claim(c_norm, reference_blob):
        return True
    tokens = _extract_cjk_tokens(c_norm)
    content_tokens = [t for t in tokens if t not in _COMMON_STORY_ANCHORS]
    if not content_tokens:
        return False
    matched = [t for t in content_tokens if _cjk_token_grounded_in_reference(t, reference_blob)]
    if matched:
        return False
    unmatched = [t for t in content_tokens if not _cjk_token_grounded_in_reference(t, reference_blob)]
    if not unmatched:
        return False
    max_u = max(len(x) for x in unmatched)
    return max_u >= 3


def looks_likely_ungrounded_in_book(
    student_text: str,
    book_pack: Optional[dict[str, Any]],
    stage: str = "O",
) -> bool:
    if (stage or "O").strip().upper() == "D":
        return False

    text = (student_text or "").strip()
    if len(text) >= 3 and looks_likely_latin_hallucination(text, book_pack):
        return True
    if looks_likely_factual_mismatch(student_text, book_pack):
        return True

    if len(text) < 4:
        return False
    if looks_obviously_offtopic(text, book_pack):
        return False

    reference_blob = extract_story_reference_blob(book_pack)
    if not reference_blob:
        return False
    if not _eligible_for_grounding_overlap_check(text, book_pack):
        return False

    for clause in _split_story_grounding_clauses(text):
        if _clause_looks_ungrounded_vs_reference(clause, reference_blob):
            return True

    tokens = _extract_cjk_tokens(text)
    if not tokens:
        return False
    content_tokens = [t for t in tokens if t not in _COMMON_STORY_ANCHORS]
    if len(content_tokens) < 2:
        return False

    matched = [t for t in content_tokens if _cjk_token_grounded_in_reference(t, reference_blob)]
    if matched:
        return False

    return True


def _book_reference_mentions(book_pack: Optional[dict[str, Any]], term: str) -> bool:
    if not isinstance(book_pack, dict) or not term:
        return False
    blob = extract_story_reference_blob(book_pack)
    return term in (blob or "")







# Near-synonym clusters: student wording vs book wording must not be treated as factual error.
_BOOK_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    (
        "獨占",
        "獨佔",
        "自己吃",
        "不想分",
        "不分享",
        "不願分享",
        "不願意分享",
        "不肯分享",
        "不給別人",
        "別人想吃他也不給",
        "想吃他也不給",
        "想吃也不給",
        "都不給",
        "霸著",
    ),
    ("大口吃", "大口", "狼吞虎嚥"),
    ("藏進倉庫", "藏到倉庫", "藏進", "藏到屋後", "藏起來"),
    ("柿子蒂", "蒂"),
    ("哎喲奶奶", "哎唷奶奶", "阿婆", "奶奶"),
    ("用柿子蒂打陀螺", "拿柿子蒂打陀螺", "柿子蒂當陀螺", "柿子蒂陀螺"),
    ("把葉子給大家", "拿葉子給大家", "給小朋友葉子", "把剩下的葉子提供給小朋友"),
    # 葉子段：書裡小朋友要做綠葉子項鍊、葉子娃娃；不得判成捏造
    (
        "項鍊",
        "葉子項鍊",
        "綠葉子項鍊",
        "娃娃",
        "葉子娃娃",
        "項鍊和娃娃",
        "做成項鍊",
        "做成娃娃",
        "葉子做成項鍊",
        "葉子做成項鍊和娃娃",
        "把葉子做成",
        "玩著葉子",
        "用葉子玩",
        "葉子做成",
    ),
    # 樹枝／枯枝／玩具：書裡是樹枝給大家玩；學生寫枯枝、小樹枝、好玩的玩具都算近義
    (
        "樹枝",
        "枯枝",
        "小樹枝",
        "枝條",
        "樹枝給大家",
        "把樹枝給",
        "給樹枝",
        "用樹枝",
        "串麵糰",
        "烤麵包",
        "好玩的玩具",
        "變成玩具",
        "當玩具",
    ),
)


_BOOK_EVENT_PARAPHRASE_GROUPS_BY_TITLE: dict[str, tuple[tuple[str, ...], ...]] = {
    "阿松爺爺的柿子樹": _BOOK_SYNONYM_GROUPS
    + (
        ("砍樹", "把樹砍掉", "樹都被他砍掉", "連樹都砍", "砍光柿子樹"),
        ("一起撒種子", "大家撒種子", "把種子種下去", "種下柿子種子"),
    ),
    "朱家故事": (
        ("催朱太太準備早飯", "叫媽媽做早餐", "叫媽媽準備早餐", "要媽媽煮飯", "催媽媽做飯"),
        ("做家事", "包辦家事", "洗碗洗衣", "打掃洗衣", "家事都她做", "媽媽一直做家事"),
        (
            "找不到朱太太",
            "朱太太不在",
            "朱太太離開家",
            "媽媽離家",
            "媽媽不在家",
            "媽媽走了",
            "媽媽暫時離開",
        ),
        ("像豬圈", "家裡很亂", "家裡亂七八糟", "家裡變得很髒", "沒人整理家裡"),
        ("一起分工", "一起做家事", "大家幫忙", "全家幫忙", "爸爸和孩子開始做家事"),
        ("修車", "修理車子", "把車修好", "媽媽會修車", "修好了車子", "修好車子", "幫忙修好車子"),
        ("留下來", "留了下來", "把他們留下來", "哀求留下來", "決定留下", "朱太太就留了下來"),
        ("車子", "一輛車", "漂亮的車", "車庫"),
        ("看電視", "看電視機", "坐在沙發上看電視", "躺在沙發上看電視"),
        ("變成豬", "變成小豬", "變成豬的樣子", "豬鼻子", "豬耳朵", "長出豬鼻", "像豬一樣"),
    ),
    "不會寫字的獅子": (
        ("不會寫字", "不識字", "不會寫信", "不知道怎麼寫字", "不懂得寫字"),
        ("請猴子幫他寫信", "找猴子代寫", "請猴子寫信", "叫猴子幫忙寫"),
        ("請其他動物幫忙", "找動物代寫", "請別人幫寫", "請動物幫他寫信"),
        ("不是自己想說的話", "不是他的想法", "信裡不是他想講的", "寫的都不是他的話"),
        ("生氣地把信撕掉", "生氣撕信", "把信撕了", "氣得撕掉信"),
        ("開始學認字", "開始學寫字", "母獅子教他認字", "母獅子陪他學", "跟母獅子學認字"),
    ),
}


def _event_paraphrase_groups_for_book(
    book_pack: Optional[dict[str, Any]],
) -> tuple[tuple[str, ...], ...]:
    title = normalize_match_text(str((book_pack or {}).get("book_title") or ""))
    for book_title, groups in _BOOK_EVENT_PARAPHRASE_GROUPS_BY_TITLE.items():
        if normalize_match_text(book_title) in title:
            return groups
    return _BOOK_SYNONYM_GROUPS


def student_uses_supported_event_paraphrase(
    student_text: str,
    book_pack: Optional[dict[str, Any]],
    *,
    focus_text: str = "",
) -> bool:
    """Whether the checker-targeted wording is a known paraphrase of an in-book event.

    ``focus_text`` should be the exact unsupported span or feedback line. Requiring
    the same concept in the draft, focus, and book keeps this from excusing a
    separate fabricated event elsewhere in the paragraph.
    """
    draft = normalize_match_text(student_text)
    focus = normalize_match_text(focus_text)
    if not draft or not focus or not isinstance(book_pack, dict):
        return False

    reference_blob = extract_story_reference_blob(book_pack)
    # A shared character name is not enough to make an entire event a
    # paraphrase. Reject an explicit verb-person relation, while avoiding the
    # broad action heuristic here because Chinese clause boundaries can make
    # valid text such as「別人想吃，他也不給」look like「吃他」.
    action_spans = re.findall(
        rf"[一-龥]{{0,4}}{_ACTION_EVENT_VERB_RE}[一-龥]{{0,4}}",
        focus,
    )
    for action_span in action_spans:
        match = re.search(_ACTION_EVENT_VERB_RE, action_span)
        if match and _has_unsupported_person_target(
            action_span,
            match.group(0),
            reference_blob,
        ):
            return False
    if extract_wrong_concrete_noun(focus, book_pack):
        return False

    for group in _event_paraphrase_groups_for_book(book_pack):
        draft_hits = [term for term in group if normalize_match_text(term) in draft]
        focus_hits = [term for term in group if normalize_match_text(term) in focus]
        book_hits = [term for term in group if _book_reference_mentions(book_pack, term)]
        if draft_hits and focus_hits and book_hits:
            return True
    return False


_OVERSTRICT_NITPICK_CUES: tuple[str, ...] = (
    "更符合故事",
    "寫得更符合",
    "用途需要",
    "用途要",
    "用途不",
    "跟書裡不太一樣",
    "和書裡不一樣",
    "書裡沒有",
    "故事裡沒有",
    "故事裡其實沒有",
    "對齊教材",
    "改成書裡",
    "書裡比較像",
    "書裡實際",
    "不像書裡",
    "這個詞好像不在",
    "不是書裡",
    "不一致",
    "情節不一致",
    "教材情節",
    "需要確認",
    "實際發生的事",
)

_FEEDBACK_QUOTE_RE = re.compile(r"[「『]([^」』]{2,60})[」』]")
# Concrete book-supported markers: if feedback challenges a quote containing these
# and they appear in the book blob, treat as false grounding (not hard error).
_BOOK_SUPPORTED_MARKERS: tuple[str, ...] = (
    "項鍊",
    "娃娃",
    "葉子娃娃",
    "綠葉子項鍊",
    "柿子蒂",
    "陀螺",
    "枯葉",
    "樹葉",
    "葉子",
    "樹枝",
    "枯枝",
    "串麵糰",
    "麵粉糰",
    "烤麵包",
    "香味",
    "狼吞虎嚥",
    "圍牆",
    "抱著樹枝",
    "倉庫",
    "樹樁",
    "種子",
    "打陀螺",
)

_INCOMPLETE_CLAUSE_TAIL_RE = re.compile(
    r"(?:我印象最深的是|一開始|後來|然後|最後|故事裡)"
    r"(?:[，,：:][^。．.…\n]{0,6})?"
    r"[。．.…]*\s*$"
)


def _focus_looks_like_overstrict_nitpick(focus: str) -> bool:
    t = (focus or "").strip()
    if not t:
        return False
    return any(c in t for c in _OVERSTRICT_NITPICK_CUES)


def _feedback_challenges_supported_synonym(
    student_text: str,
    book_pack: Optional[dict[str, Any]],
    focus_text: str,
) -> bool:
    """True when feedback nitpicks a near-synonym the draft already supports via the book."""
    draft = normalize_match_text(student_text)
    focus = normalize_match_text(focus_text)
    if not draft or not focus or not isinstance(book_pack, dict):
        return False
    if not _focus_looks_like_overstrict_nitpick(focus_text):
        return False
    for group in _event_paraphrase_groups_for_book(book_pack):
        draft_hits = [term for term in group if normalize_match_text(term) in draft]
        book_hits = [term for term in group if _book_reference_mentions(book_pack, term)]
        if not draft_hits or not book_hits:
            continue
        focus_hits = [term for term in group if normalize_match_text(term) in focus]
        if focus_hits or any(normalize_match_text(term) in focus for term in draft_hits):
            return True
    return False


def _feedback_rejects_book_supported_quote(
    student_text: str,
    book_pack: Optional[dict[str, Any]],
    focus_text: str,
) -> bool:
    """True when feedback quotes a draft span whose book markers are actually in-book.

    Catches lines like「把葉子做成項鍊和娃娃」…和教材情節不一致 when 項鍊／娃娃
    are in the story excerpts.
    """
    if not isinstance(book_pack, dict):
        return False
    focus_raw = (focus_text or "").strip()
    if not focus_raw or not _focus_looks_like_overstrict_nitpick(focus_raw):
        return False
    draft = normalize_match_text(student_text)
    blob = extract_story_reference_blob(book_pack)
    if not draft or not blob:
        return False
    for quoted in _FEEDBACK_QUOTE_RE.findall(focus_raw):
        q_norm = normalize_match_text(quoted)
        if len(q_norm) < 4 or q_norm not in draft:
            continue
        if q_norm in blob:
            return True
        markers = [m for m in _BOOK_SUPPORTED_MARKERS if m in quoted]
        if not markers:
            continue
        if all(normalize_match_text(m) in blob for m in markers):
            return True
    return False


def _o_draft_has_passable_substance(student_text: str) -> bool:
    t = (student_text or "").strip()
    if len(t) < 24:
        return False
    person = any(
        p in t
        for p in (
            "爺爺",
            "奶奶",
            "阿松",
            "哎喲",
            "哎唷",
            "小朋友",
            "孩子",
            "媽媽",
            "爸爸",
            "獅子",
            "朱太",
            "朱家",
        )
    )
    event = any(e in t for e in ("給", "吃", "藏", "砍", "分享", "玩", "做", "拿", "搬", "種", "寫", "撕"))
    sequence = any(m in t for m in ("一開始", "後來", "然後", "最後", "隔天", "接著", "可是", "但是"))
    return bool(person and event and (sequence or len(t) >= 40))


def soften_overstrict_grounding_feedback(
    student_text: str,
    book_pack: Optional[dict[str, Any]],
    stage: str,
    ok: bool,
    missing: list[str],
    suggestions: list[str],
) -> tuple[bool, list[str], list[str]]:
    """Strip false near-synonym grounding nitpicks; prefer incomplete-clause or pass.

    B3 post-process: when the model rejects 枯枝／自己吃／砍光光 style paraphrases,
    clear that grounding miss and either (1) ask to finish a dangling clause or
    (2) pass if the draft already meets the stage bar.
    """
    stage_u = (stage or "O").strip().upper()
    if stage_u == "D" or not isinstance(book_pack, dict):
        return ok, list(missing or []), list(suggestions or [])

    miss = [str(m).strip() for m in (missing or []) if str(m).strip()]
    sug = [str(s).strip() for s in (suggestions or []) if str(s).strip()]
    if not miss and ok:
        return True, [], sug[:1]

    focus = " ".join([*miss, *sug])
    if not focus.strip():
        return ok, miss, sug

    paraphrase_ok = student_uses_supported_event_paraphrase(
        student_text, book_pack, focus_text=focus
    )
    synonym_nitpick = _feedback_challenges_supported_synonym(
        student_text, book_pack, focus
    )
    quoted_in_book = _feedback_rejects_book_supported_quote(
        student_text, book_pack, focus
    )
    if not paraphrase_ok and not synonym_nitpick and not quoted_in_book:
        return ok, miss, sug

    draft = (student_text or "").strip()
    if _INCOMPLETE_CLAUSE_TAIL_RE.search(draft):
        return (
            False,
            ["最後那一句好像還沒寫完。"],
            ["印象最深的是哪一件事？把它寫完整。"],
        )

    if stage_u == "O" and _o_draft_has_passable_substance(draft):
        return True, [], []
    if stage_u in ("R", "I") and len(draft) >= 20:
        return True, [], []

    # Soften grounding wording but keep a single content ask if still failing.
    if not ok:
        return (
            False,
            ["再把故事裡誰做了什麼寫清楚一點。"],
            ["故事裡，誰做了什麼？"],
        )
    return True, [], []


def synthesis_mismatch_quote_is_book_supported(
    quote: str,
    student_text: str,
    book_pack: Optional[dict[str, Any]],
) -> bool:
    """True when a synthesis 'mismatch' quote is actually supported by the book pack.

    Used to drop false contradictions before the synthesis coach is forced to
    say the sentence is not in the story (common with near-verbatim book paste).
    """
    q = (quote or "").strip().strip("「」\"' ")
    if len(q) < 4 or not isinstance(book_pack, dict):
        return False
    # Real hard errors (wrong food / absurd props) stay mismatches.
    if extract_wrong_concrete_noun(q, book_pack) or extract_wrong_concrete_noun(
        student_text, book_pack
    ):
        return False
    blob = extract_story_reference_blob(book_pack)
    if not blob:
        return False
    qn = normalize_match_text(q)
    # Short book dialogue such as 「求求你留下來吧」 is 7 characters after
    # punctuation is removed. The raw quote is already required to be at least 4.
    if len(qn) >= 4 and qn in blob:
        return True
    # Long contiguous overlap with book blob (verbatim paste with light edits).
    if len(qn) >= 16:
        window = min(36, len(qn))
        for i in range(0, len(qn) - window + 1, max(1, window // 3)):
            if qn[i : i + window] in blob:
                return True
    if student_uses_supported_event_paraphrase(
        student_text or q, book_pack, focus_text=q
    ):
        return True
    # Marker-heavy book lines (項鍊／烤麵包／香味／樹枝…) should not be denied.
    markers_hit = [m for m in _BOOK_SUPPORTED_MARKERS if m in q]
    if markers_hit and all(normalize_match_text(m) in blob for m in markers_hit):
        return True
    return False


_STUDENT_LIFE_MARKERS: tuple[str, ...] = (
    "書包",
    "我家",
    "我們家",
    "我家裡",
    "我們班",
)


def _story_character_names(book_pack: Optional[dict[str, Any]]) -> tuple[str, ...]:
    names = ["朱先生", "朱太太", "小吉", "小利", "朱家"]
    if isinstance(book_pack, dict):
        for item in book_pack.get("characters") or []:
            if isinstance(item, dict):
                name = str(item.get("name") or "").strip()
            else:
                name = str(item or "").strip()
            if name and name not in names:
                names.append(name)
    return tuple(names)


def synthesis_mismatch_quote_is_student_life_example(
    quote: str,
    book_pack: Optional[dict[str, Any]],
) -> bool:
    """True when the quote is the student's own life example, not a story claim."""
    q = (quote or "").strip()
    if len(q) < 4:
        return False
    if any(name and name in q for name in _story_character_names(book_pack)):
        return False
    if extract_wrong_concrete_noun(q, book_pack):
        return False
    if any(marker in q for marker in _STUDENT_LIFE_MARKERS):
        return True
    return bool(re.search(r"(以後|下次).{0,8}我(會|要|可以)", q))


def clear_synthesis_mismatch_quote_if_book_supported(
    quote: str,
    student_text: str,
    book_pack: Optional[dict[str, Any]],
) -> str:
    """Return '' when the mismatch quote is book-supported or a life example."""
    q = (quote or "").strip()
    if not q:
        return ""
    if synthesis_mismatch_quote_is_book_supported(q, student_text, book_pack):
        return ""
    if synthesis_mismatch_quote_is_student_life_example(q, book_pack):
        return ""
    return q


