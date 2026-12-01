"""Home focus stays read-only and the study-time metric keeps its meaning."""
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

from workspace.views import home


def test_focus_is_read_only_but_todos_keep_management(monkeypatch):
    st = MagicMock()
    st.container.side_effect = lambda **kwargs: nullcontext()
    st.columns.side_effect = lambda n, **kwargs: [st] * (n if isinstance(n, int) else len(n))
    st.session_state = {}
    st.checkbox.return_value = False
    st.button.return_value = False
    monkeypatch.setattr(home, "st", st)
    focused = SimpleNamespace(id=1, title="Algorithms exam revision", category="Algorithms", status="pending")
    todo = SimpleNamespace(id=2, title="Buy milk", status="pending")
    monkeypatch.setattr(home, "focus_tasks", lambda *a: [focused])
    monkeypatch.setattr(home, "due_display", lambda *a: "Due tomorrow")
    monkeypatch.setattr(home, "simple_todo_tasks", lambda *a: [todo])
    monkeypatch.setattr(home, "completed_today", lambda *a: [])
    monkeypatch.setattr(home, "load_task_modes", lambda *a: {})
    home._home_priorities(SimpleNamespace(), {}, date(2026, 12, 1))
    assert any("Algorithms exam revision" in c.args[0] and "Due tomorrow" in c.args[0]
               for c in st.markdown.call_args_list)
    keys = [c.kwargs.get("key") for c in st.button.call_args_list]
    assert not any(key and "home_focus" in key for key in keys)
    assert "home_todo_edit_2" in keys and "home_todo_delete_2" in keys


def test_planned_study_time_still_counts_only_planned_sessions_this_week(monkeypatch):
    st = MagicMock()
    st.container.return_value = nullcontext()
    st.columns.return_value = [st, st, st]
    st.session_state = {"study_dna_later": True}
    monday, sunday = home.week_bounds(datetime.now().date())
    def session(day, duration, status="planned"):
        return SimpleNamespace(day=day, start=540, end=540 + duration, status=status)
    overview = SimpleNamespace(tasks=[], advanced=SimpleNamespace(sessions=[
        session(monday, 60), session(sunday, 90), session(monday, 30, "done"),
        session(sunday + timedelta(days=1), 120),
    ]))
    monkeypatch.setattr(home, "st", st)
    monkeypatch.setattr(home, "load_overview", lambda *a: overview)
    monkeypatch.setattr(home, "list_task_due_times", lambda *a: {})
    monkeypatch.setattr(home, "load_study_dna", lambda *a: None)
    monkeypatch.setattr(home, "required_task_ids", lambda *a: frozenset())
    monkeypatch.setattr(home, "load_progress_preferences", lambda *a: {})
    monkeypatch.setattr(home, "load_task_modes", lambda *a: {})
    for name in ("initialize_quick_tasks", "render_daily_briefing", "_home_planning_insight",
                 "_personalized_nudge", "_home_priorities", "_weekly_workload",
                 "render_deadline_runway", "render_weekly_replay"):
        monkeypatch.setattr(home, name, lambda *a, **k: None)
    home.main()
    expected = home.stat_card("Planned study time", "2h 30m", "Accepted this week")
    assert any(c.args[0] == expected for c in st.markdown.call_args_list)
