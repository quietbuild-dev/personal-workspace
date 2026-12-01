"""Home deadline rows reuse the exact Tasks priority badges."""
from contextlib import nullcontext
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

from workspace.theme import GLOBAL_CSS, priority_badge
from workspace.views import home_briefing


def test_deadline_runway_shared_badges(monkeypatch):
    st = MagicMock()
    st.container.return_value = nullcontext()
    st.session_state = {}
    st.segmented_control.return_value = 7
    monkeypatch.setattr(home_briefing, "st", st)
    tasks = tuple(SimpleNamespace(id=i, priority=i) for i in (3, 2, 1))
    items = tuple(SimpleNamespace(task_id=i, title=f"Task <{i}>", days_left=i,
                                  deadline=date(2026, 12, 4), remaining_minutes=60,
                                  done_percent=0, plannable=False,
                                  capacity_configured=False) for i in (3, 2, 1))
    monkeypatch.setattr(home_briefing, "deadline_runway", lambda *a, **k: items)
    overview = SimpleNamespace(tasks=tasks, advanced=None)
    clicked = []
    home_briefing.render_deadline_runway(
        overview, datetime(2026, 12, 1), task_actions=lambda t: clicked.append(t.id),
        priority_labels={"High": 3, "Medium": 2, "Low": 1},
    )
    rows = [c.args[0] for c in st.markdown.call_args_list if 'pw-home-due-row' in c.args[0]]
    assert len(rows) == 3
    for i, markup in zip((3, 2, 1), rows):
        assert f"<strong>Task &lt;{i}&gt;</strong> · {priority_badge(i)}" in markup
        assert "pw-home-due-track" in markup
    assert clicked == [3, 2, 1]
    assert not st.caption.called
    assert all(c.kwargs.get("unsafe_allow_html") for c in st.markdown.call_args_list[1:])


def test_due_metadata_css_does_not_override_priority_badges():
    assert ".pw-home-due-line > span {" in GLOBAL_CSS
    assert ".pw-home-due-line span {" not in GLOBAL_CSS
