"""Whether a person has turned Habits off (HUD-435).

Habits is on by default (it predates the toggle), so the rule is the reverse
of GLP-1's and the gratitude journal's: only the person's own `habits.enabled`
being JSON false turns it off. A missing row, any other value or a failed read
leaves it on. Off hides Habits; it never deletes a habit or a completion.
"""

PREF_KEY = "habits.enabled"


def habits_off(conn, user_id) -> bool:
    if not user_id:
        return False
    from .gratitude import _pref
    return _pref(conn, user_id, PREF_KEY) is False
