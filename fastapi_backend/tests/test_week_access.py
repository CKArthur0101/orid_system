from app.content.week_access import (
    DEMO_WEEK_OPEN,
    UNLOCKED_FORMAL_WEEKS,
    is_week_open_for_students,
    unlocked_formal_weeks_for_login,
)


def test_week1_to_week5_open_for_all_students_later_weeks_locked():
    assert UNLOCKED_FORMAL_WEEKS == 5
    assert DEMO_WEEK_OPEN is False
    assert is_week_open_for_students(0) is False
    assert is_week_open_for_students(1) is True
    assert is_week_open_for_students(2) is True
    assert is_week_open_for_students(3) is True
    assert is_week_open_for_students(4) is True
    assert is_week_open_for_students(5) is True
    assert is_week_open_for_students(1, login="114524020") is True
    assert is_week_open_for_students(2, login="999999999") is True
    assert is_week_open_for_students(3, login="any-student") is True
    assert is_week_open_for_students(4, login="any-student") is True
    assert is_week_open_for_students(5, login="any-student") is True
    assert unlocked_formal_weeks_for_login("114524020") == 5
    assert unlocked_formal_weeks_for_login("con_group") == 5
    assert unlocked_formal_weeks_for_login("Con_Group@example.com") == 5
    assert unlocked_formal_weeks_for_login(None) == 5
    assert unlocked_formal_weeks_for_login("any-student") == 5
    for week in range(6, 8):
        assert is_week_open_for_students(week) is False
        assert is_week_open_for_students(week, login="114524020") is False
        assert is_week_open_for_students(week, login="con_group") is False
    assert is_week_open_for_students(99) is False
    assert is_week_open_for_students(None) is False
