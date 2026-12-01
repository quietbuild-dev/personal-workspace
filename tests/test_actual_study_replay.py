"""Independent study logging and durable weekly baseline regressions."""
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock
import sqlite3

import pytest

from workspace.advanced_planner import Slot, _already_done_minutes
from workspace.advanced_repository import (
    accept_revision, load_snapshot, record_session, save_day_preferences, undo_last_plan,
)
from workspace.models import TaskDraft
from workspace.optimizer import proposal_from_slots
from workspace.quick_tasks import create_quick_task, linked_step_ids
from workspace.weekly_replay import weekly_replay

DAY = date(2026, 12, 1)
NOW = datetime(2026, 12, 1, 8)
LATER = datetime(2026, 12, 1, 12)
TOMORROW = DAY + timedelta(days=1)


def prepared(tmp_path):
    db = tmp_path / 'replay.db'
    task = create_quick_task(db, TaskDraft('Algorithms', estimate_minutes=240))
    step = linked_step_ids(db)[task]
    for day in (DAY, TOMORROW):
        save_day_preferences(db, day, 300, 480, 1200)
    snap = load_snapshot(db)
    proposal = proposal_from_slots(snap, NOW, (Slot(step, DAY, 540, 660), Slot(step, TOMORROW, 540, 660)))
    accept_revision(db, proposal, NOW)
    return db, step


@pytest.mark.parametrize('actual,work', [(45,120), (150,120), (90,30), (60,0)])
def test_time_and_work_are_independent(tmp_path, actual, work):
    db, _ = prepared(tmp_path)
    session = load_snapshot(db).sessions[0]
    record_session(db, session.id, 'done', actual, work_completed_minutes=work, now=LATER)
    snap = load_snapshot(db)
    assert snap.sessions[0].actual_minutes == actual
    assert snap.sessions[0].work_completed_minutes == work
    assert snap.steps[0].remaining_minutes == 240-work
    assert _already_done_minutes(snap)[DAY] == actual
    summary = weekly_replay(snap, DAY)
    assert summary.finished_minutes == actual
    assert summary.booked_minutes == 240
    assert summary.legacy_minutes == 0


@pytest.mark.parametrize('actual,work', [(0,120), (45,-1), (45,121), (1441,120), (45,True)])
def test_invalid_logging_is_atomic(tmp_path, actual, work):
    db, _ = prepared(tmp_path)
    snap = load_snapshot(db)
    with pytest.raises(ValueError):
        record_session(db, snap.sessions[0].id, 'done', actual, work_completed_minutes=work, now=LATER)
    assert load_snapshot(db) == snap


def test_first_plan_survives_replanning_and_undo(tmp_path):
    db, step = prepared(tmp_path)
    snap = load_snapshot(db)
    record_session(db, snap.sessions[0].id, 'done', 45, work_completed_minutes=120, now=LATER)
    snap = load_snapshot(db)
    revised = proposal_from_slots(snap, LATER, (Slot(step, TOMORROW, 720, 780),))
    accept_revision(db, revised, LATER)
    after = load_snapshot(db)
    replay = weekly_replay(after, DAY)
    assert replay.booked_minutes == 240
    assert replay.pending_minutes == 60
    assert replay.finished_minutes == 45
    assert replay.baseline_source == 'original'
    assert replay.subjects[0].booked_minutes == 240
    undo_last_plan(db, LATER)
    assert load_snapshot(db).sessions == snap.sessions
    assert weekly_replay(load_snapshot(db), DAY).booked_minutes == 240


def test_migration_keeps_legacy_values_and_captures_retained_bookings(tmp_path):
    db, step = prepared(tmp_path)
    session = load_snapshot(db).sessions[0]
    record_session(db, session.id, 'done', 55, now=LATER)
    with sqlite3.connect(db) as conn:
        conn.execute('DROP TABLE weekly_replay_baselines')
        conn.execute('ALTER TABLE scheduled_sessions DROP COLUMN work_completed_minutes')
    snap = load_snapshot(db)
    assert snap.sessions[0].actual_minutes == 55
    assert snap.sessions[0].work_completed_minutes is None
    assert weekly_replay(snap, DAY).legacy_minutes == 55
    assert weekly_replay(snap, DAY).baseline_source == 'current'
    revised = proposal_from_slots(snap, LATER, (Slot(step, TOMORROW, 720, 780),))
    accept_revision(db, revised, LATER)
    summary = weekly_replay(load_snapshot(db), DAY)
    assert summary.booked_minutes == 240
    assert summary.finished_minutes == 55
    assert summary.baseline_source == 'retained'


def test_missed_stays_zero(tmp_path):
    db, _ = prepared(tmp_path)
    snap = load_snapshot(db)
    record_session(db, snap.sessions[0].id, 'missed', now=LATER)
    after = load_snapshot(db)
    assert after.steps[0].remaining_minutes == 240
    assert weekly_replay(after, DAY).finished_minutes == 0
    assert weekly_replay(after, DAY).missed_minutes == 120


@pytest.mark.parametrize('status,actual,left,expected', [('Done',45,0,120), ('Partially done',90,90,30), ('Done',None,0,None)])
def test_active_calendar_form(tmp_path, monkeypatch, status, actual, left, expected):
    from workspace.views import week
    db, _ = prepared(tmp_path)
    ui = MagicMock()
    ui.container.side_effect = lambda **_: nullcontext()
    ui.expander.side_effect = lambda *_, **__: nullcontext()
    ui.form.side_effect = lambda *_, **__: nullcontext()
    ui.selectbox.return_value = status
    ui.number_input.side_effect = lambda label, **_: actual if label == 'Minutes actually studied' else left
    ui.form_submit_button.return_value = True
    ui.session_state = {}
    monkeypatch.setattr(week, 'st', ui)
    monkeypatch.setattr(week, 'DEFAULT_DB_PATH', db)
    before = load_snapshot(db)
    week._selected_session(before, before.sessions[0].id, LATER)
    after = load_snapshot(db)
    if expected is None:
        assert after == before
        ui.error.assert_called_once()
    else:
        assert after.sessions[0].actual_minutes == actual
        assert after.sessions[0].work_completed_minutes == expected
        assert after.steps[0].remaining_minutes == 240-expected
