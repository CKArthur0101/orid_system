"""Which student-facing weeks are open right now.

Formal experiment weeks are 1..TOTAL_WEEKS. Week 0 is the practice / briefing
sandbox ("系統練習") so teachers can demo without touching research week 1.
"""
from __future__ import annotations

from app.content.week_plan import DEMO_WEEK, is_valid_week

# 0 = lock all formal weeks 1..7. Raise this when the experiment opens each week.
UNLOCKED_FORMAL_WEEKS = 5

# Practice week stays available for briefing / system walkthrough.
DEMO_WEEK_OPEN = False

# Per-login preview: login (email local-part or full email) → max unlocked formal week.
# Overrides the global lock for that account only when higher than UNLOCKED_FORMAL_WEEKS.
WEEK_PREVIEW_ALLOWLIST: dict[str, int] = {
    "114524020": 5,  # preview through Week 5 朱家整合寫作 (experimental)
    "con_group": 5,  # preview through Week 5 朱家整合寫作 (control)
}



def _login_keys(login: str | None) -> set[str]:
    raw = (login or "").strip().lower()
    if not raw:
        return set()
    keys = {raw}
    if "@" in raw:
        keys.add(raw.split("@", 1)[0])
    return keys


def unlocked_formal_weeks_for_login(login: str | None = None) -> int:
    """Effective max formal week (inclusive) for this login."""
    base = UNLOCKED_FORMAL_WEEKS
    preview: int | None = None
    for key in _login_keys(login):
        if key in WEEK_PREVIEW_ALLOWLIST:
            preview = int(WEEK_PREVIEW_ALLOWLIST[key])
            break
    if preview is None:
        return base
    return max(base, preview)


def is_week_open_for_students(week: int | None, *, login: str | None = None) -> bool:
    if not isinstance(week, int) or not is_valid_week(week):
        return False
    if week == DEMO_WEEK:
        return DEMO_WEEK_OPEN
    return 1 <= week <= unlocked_formal_weeks_for_login(login)
