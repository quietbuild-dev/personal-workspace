"""Direct Home/Tasks management and non-destructive metadata edits."""

from contextlib import nullcontext
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from workspace.advanced_planner import make_revision
from workspace.advanced_repository import (
    accept_revision,
    add_step,
    add_window,
    list_task_due_times,
    load_snapshot,
    record_session,
    set_task_dependencies,
    set_timed_remaining,
)
from workspace.models import TaskDraft
from workspace.overview import load_overview
from workspace.quick_tasks import (
    create_quick_task,
    edit_task_metadata,
    linked_step_ids,
    toggle_quick_task,
)
from workspace.repository import list_tasks
from workspace.study_dna import required_task_ids
from workspace.task_modes import load_task_modes, save_task_mode

DAY = date(2026, 12, 2)
NOW = datetime(2026, 12, 2, 8)


def test_metadata_edit_preserves_accepted_session_and_actual_progress(tmp_path):
    db = tmp_path / "test.db"
    task_id = create_quick_task(db, TaskDraft("Study", deadline=DAY, estimate_minutes=90))
    add_window(db, DAY, 9 * 60, 12 * 60)
    accept_revision(db, make_revision(load_snapshot(db), NOW), NOW)
    saved = load_snapshot(db).sessions[0]
    record_session(db, saved.id, "done", 20, now=datetime(2026, 12, 2, 12))
    before = load_snapshot(db)
    old = list_tasks(db)[0]
    edit_task_metadata(
        db, task_id, TaskDraft("Study revised", "Study", DAY + timedelta(days=1), 3, 90),
        due_minute=17 * 60 + 15,
    )
    after = load_snapshot(db)
    assert after.steps[0].remaining_minutes == 70
    assert after.sessions == before.sessions
    current = list_tasks(db)[0]
    assert current.id == old.id and current.created_at == old.created_at
    assert current.remaining_minutes == old.remaining_minutes
    assert current.status == old.status
    assert current.title == "Study revised" and current.priority == 3
    assert list_task_due_times(db) == {task_id: 1035}


def test_metadata_only_edit_does_not_finish_pending_task_with_zero_timed_work(tmp_path):
    db = tmp_path / "test.db"
    task_id = create_quick_task(db, TaskDraft("Assignment"))
    add_step(db, task_id, "Submit", "checklist")
    set_timed_remaining(db, linked_step_ids(db)[task_id], 0)
    edit_task_metadata(db, task_id, TaskDraft("Renamed"), due_minute=None)
    assert list_tasks(db)[0].status == "pending"
    assert load_snapshot(db).steps[0].remaining_minutes == 0
    assert not load_snapshot(db).steps[1].checked


def test_completed_todo_can_be_renamed_without_reopening(tmp_path):
    db = tmp_path / "test.db"
    task_id = create_quick_task(db, TaskDraft("Call", deadline=DAY), schedule=False, due_minute=900)
    save_task_mode(db, task_id, "simple")
    toggle_quick_task(db, task_id, True)
    old = list_tasks(db)[0]
    edit_task_metadata(db, task_id, TaskDraft("Call office"), due_minute=None)
    current = list_tasks(db)[0]
    assert current.completed_at == old.completed_at
    assert current.status == "completed" and current.remaining_minutes == 0
    assert current.deadline is None and not list_task_due_times(db)
    assert load_task_modes(db) == {task_id: "simple"}


def test_invalid_metadata_does_not_write(tmp_path):
    db = tmp_path / "test.db"
    task_id = create_quick_task(db, TaskDraft("Original"))
    before = list_tasks(db)
    with pytest.raises(ValueError):
        edit_task_metadata(db, task_id, TaskDraft("Changed"), due_minute=900)
    with pytest.raises(ValueError):
        edit_task_metadata(db, task_id + 1, TaskDraft("Missing"), due_minute=None)
    assert list_tasks(db) == before


class FakeRerun(BaseException):
    pass


@pytest.fixture
def ui(tmp_path, monkeypatch):
    pytest.importorskip("streamlit")
    from workspace.views import home

    db = tmp_path / "test.db"
    st = MagicMock()
    st.session_state = {}
    st.container.side_effect = lambda **_: nullcontext()
    st.expander.side_effect = lambda *_, **__: nullcontext()
    st.form.side_effect = lambda *_, **__: nullcontext()
    st.columns.side_effect = lambda n, **_: [st] * (n if isinstance(n, int) else len(n))
    st.rerun.side_effect = FakeRerun()
    pressed, inputs = set(), {}
    st.button.side_effect = lambda label, key=None, disabled=False, **_: (
        not disabled and (key in pressed or label in pressed)
    )
    st.form_submit_button.side_effect = lambda label, **_: label in pressed
    st.checkbox.side_effect = lambda label, value=False, key=None, **_: inputs.get(key, inputs.get(label, value))
    st.text_input.side_effect = lambda label, value="", **_: inputs.get(label, value)
    st.date_input.side_effect = lambda label, value=None, **_: inputs.get(label, value)
    st.number_input.side_effect = lambda label, value=0, **_: inputs.get(label, value)
    st.selectbox.side_effect = lambda label, options, index=0, **_: inputs.get(label, list(options)[index])
    monkeypatch.setattr(home, "st", st)
    monkeypatch.setattr(home, "DEFAULT_DB_PATH", db)
    return home, db, st, pressed, inputs


def _home(ui):
    home, db, _, _, _ = ui
    home._home_priorities(load_overview(db, DAY), list_task_due_times(db), DAY)


def _board(ui):
    home, db, _, _, _ = ui
    home._task_rows(load_overview(db, DAY), list_task_due_times(db), ("Personal", "Study", "Errands"))


def test_home_todo_direct_edit_and_delete_with_confirmation(ui):
    _, db, st, pressed, inputs = ui
    task_id = create_quick_task(db, TaskDraft("Buy milk"), schedule=False)
    save_task_mode(db, task_id, "simple")
    _home(ui)
    keys = [c.kwargs.get("key") for c in st.button.call_args_list]
    assert f"home_todo_edit_{task_id}" in keys and f"home_todo_delete_{task_id}" in keys
    pressed.add(f"home_todo_edit_{task_id}")
    with pytest.raises(FakeRerun):
        _home(ui)
    pressed.clear()
    _home(ui)
    assert any(c.args[0] == "Task name" and c.kwargs["value"] == "Buy milk" for c in st.text_input.call_args_list)
    assert not st.number_input.called  # No irrelevant internal duration for a simple to-do.
    inputs.update({"Task name": "Buy groceries", "Deadline": DAY, "Category": "Errands", "Priority": "High"})
    pressed.add("Save changes")
    with pytest.raises(FakeRerun):
        _home(ui)
    saved = list_tasks(db)[0]
    assert (saved.title, saved.category, saved.deadline, saved.priority) == ("Buy groceries", "Errands", DAY, 3)
    assert not st.session_state.get("task_management")
    assert load_task_modes(db)[task_id] == "simple"
    assert task_id not in required_task_ids(db, (saved,))
    assert not load_snapshot(db).steps

    pressed.clear()
    inputs.clear()
    pressed.add(f"home_todo_delete_{task_id}")
    with pytest.raises(FakeRerun):
        _home(ui)
    pressed.clear()
    st.checkbox.reset_mock()
    _home(ui)
    assert len(list_tasks(db)) == 1
    assert not any("I understand" in c.args[0] for c in st.checkbox.call_args_list)
    pressed.add(f"home_todo_cancel_manage_{task_id}")
    with pytest.raises(FakeRerun):
        _home(ui)
    assert len(list_tasks(db)) == 1
    pressed.clear()
    pressed.add(f"home_todo_delete_{task_id}")
    with pytest.raises(FakeRerun):
        _home(ui)
    pressed.clear()
    pressed.add(f"manage_home_todo_{task_id}_{st.session_state['edit_task_rev']}_delete")
    with pytest.raises(FakeRerun):
        _home(ui)
    assert not list_tasks(db)
    assert not st.session_state.get("task_management")


def test_task_board_direct_delete_cascades_and_preserves_other_task(ui):
    _, db, st, pressed, inputs = ui
    task_id = create_quick_task(db, TaskDraft("Assignment", deadline=DAY))
    other = create_quick_task(db, TaskDraft("Other", deadline=DAY))
    add_window(db, DAY, 540, 780)
    set_task_dependencies(db, other, [task_id])
    accept_revision(db, make_revision(load_snapshot(db), NOW), NOW)
    assert load_snapshot(db).sessions
    removed_step = linked_step_ids(db)[task_id]
    pressed.add(f"task_board_delete_{task_id}")
    with pytest.raises(FakeRerun):
        _board(ui)
    pressed.clear()
    pressed.add(f"manage_task_board_{task_id}_{st.session_state['edit_task_rev']}_delete")
    with pytest.raises(FakeRerun):
        _board(ui)
    assert [t.id for t in list_tasks(db)] == [other]
    snapshot = load_snapshot(db)
    assert not snapshot.dependencies
    assert all(s.task_id != task_id for s in snapshot.steps)
    assert all(s.step_id != removed_step for s in snapshot.sessions)
    assert not st.session_state.get("task_management")


def test_board_edit_and_cancel_do_not_change_other_items(ui):
    _, db, st, pressed, inputs = ui
    task_id = create_quick_task(db, TaskDraft("Study"))
    other = create_quick_task(db, TaskDraft("Other"))
    pressed.add(f"task_board_edit_{task_id}")
    with pytest.raises(FakeRerun):
        _board(ui)
    pressed.clear()
    inputs["Task name"] = "Unsaved name"
    pressed.add(f"task_board_cancel_manage_{task_id}")
    with pytest.raises(FakeRerun):
        _board(ui)
    assert {t.id: t.title for t in list_tasks(db)} == {task_id: "Study", other: "Other"}
    pressed.clear()
    pressed.add(f"task_board_edit_{task_id}")
    with pytest.raises(FakeRerun):
        _board(ui)
    pressed.clear()
    inputs["Task name"] = "Revised study"
    pressed.add("Save changes")
    with pytest.raises(FakeRerun):
        _board(ui)
    assert {t.id: t.title for t in list_tasks(db)} == {task_id: "Revised study", other: "Other"}
    assert not st.session_state.get("task_management")


def test_completed_items_only_offer_undo(ui, monkeypatch):
    home, db, st, pressed, inputs = ui
    task_id = create_quick_task(db, TaskDraft("Finished to-do"), schedule=False)
    save_task_mode(db, task_id, "simple")
    toggle_quick_task(db, task_id, True)
    monkeypatch.setattr(home, "completed_today", lambda overview, today: list(overview.tasks))
    _home(ui)
    keys = [c.kwargs.get("key") for c in st.button.call_args_list]
    assert f"home_undo_completed_{task_id}" in keys
    assert not any(k and ("_edit_" in k or "_delete_" in k) for k in keys)
    st.button.reset_mock()
    inputs["Show completed tasks"] = True
    st.session_state["open_task_details"] = task_id
    st.session_state["task_management"] = ("task_board", task_id, "delete")
    _board(ui)
    keys = [c.kwargs.get("key") for c in st.button.call_args_list]
    assert f"done_{task_id}" in keys
    assert not any(k and ("_edit_" in k or "_delete_" in k or k == f"details_{task_id}") for k in keys)
    pressed.add(f"done_{task_id}")
    with pytest.raises(FakeRerun):
        _board(ui)
    assert list_tasks(db)[0].status == "pending"
    assert not st.session_state.get("task_management")


def test_todo_actions_use_compact_native_icons(ui):
    _, db, st, _, _ = ui
    task_id = create_quick_task(db, TaskDraft("Buy milk"), schedule=False)
    save_task_mode(db, task_id, "simple")
    _home(ui)
    calls = {c.kwargs.get("key"): c for c in st.button.call_args_list}
    for action, icon in (("edit", ":material/edit:"), ("delete", ":material/delete_outline:")):
        call = calls[f"home_todo_{action}_{task_id}"]
        assert call.args[0] == icon and call.kwargs["type"] == "tertiary"
        assert call.kwargs["help"]
    assert any(c.args[0] == [8, 1, 1] for c in st.columns.call_args_list)


def test_board_management_uses_done_and_details_columns(ui, monkeypatch):
    home, db, st, _, _ = ui
    task_id = create_quick_task(db, TaskDraft("Assignment"))
    columns = [MagicMock(name=f"column{i}") for i in range(4)]
    old_columns = st.columns.side_effect
    st.columns.side_effect = lambda n, **kw: columns if n == [5, 1.1, 1.1, 1.3] else old_columns(n, **kw)
    manage = MagicMock()
    monkeypatch.setattr(home, "_task_management_buttons", manage)
    _board(ui)
    args = manage.call_args.args
    assert args[0].id == task_id and args[1] is columns[1] and args[2] is columns[3]
    assert manage.call_args.kwargs["key_prefix"] == "task_board"
