from datetime import date
import json
import sqlite3
from contextlib import closing

import pytest

from workspace.advanced_repository import add_fixed_event, load_snapshot, StaleProposalError
from workspace.models import TaskDraft
from workspace.quick_tasks import create_quick_task, linked_step_ids
from workspace.repository import list_tasks, initialize_database
from workspace.study_dna import load_study_dna, save_study_dna, StudyDNA
from workspace.task_modes import load_task_modes
from workspace.workspace_import import import_workspace, preview_workspace, parse_workspace, sample_workspace

TODAY = date(2026, 12, 1)


def payload(**kwargs):
    return json.dumps({"version": 1, **kwargs}).encode()


def row(db, sql):
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute(sql).fetchall()


def test_sample_import_and_real_planner_relationships(tmp_path):
    db = tmp_path / 'workspace.db'
    data = sample_workspace(TODAY)
    preview = preview_workspace(db, data)
    assert not db.exists()
    import_workspace(db, data, preview)
    tasks = {t.title: t for t in list_tasks(db)}
    snapshot = load_snapshot(db)
    assert len(tasks) == 10 and len(snapshot.events) == 12
    assert len(snapshot.budgets) == 9 and len(snapshot.preferences) == 9
    assert len(snapshot.sessions) == 0
    assert len(linked_step_ids(db)) == 6
    assert load_task_modes(db)[tasks['Email teaching assistant'].id] == 'simple'
    assert tasks['Statistics problem set'].priority == 3
    assert tasks['Statistics problem set'].remaining_minutes == 180
    assert any(s.deadline_minute == 1080 for s in snapshot.steps)
    assert sum(s.kind == 'checklist' for s in snapshot.steps) == 5
    assert [(d.task_id, d.prerequisite_id) for d in snapshot.dependencies] == [(tasks['Rehearse project demo'].id, tasks['SWE report outline'].id)]
    assert load_study_dna(db).concentration == 'midday'
    assert row(db, 'SELECT minutes FROM study_break_preferences') == [(5,)]
    assert any(e.kind == 'Study' for e in snapshot.events)
    before = db.read_bytes()
    with pytest.raises(ValueError, match='already exists'):
        preview_workspace(db, data)
    assert db.read_bytes() == before


def test_existing_task_and_calendar_preserved(tmp_path):
    db = tmp_path / 'personal.db'
    ident = create_quick_task(db, TaskDraft('Keep me', 'Personal'), schedule=False)
    add_fixed_event(db, 'Keep appointment', TODAY, 600, 660)
    before = db.read_bytes()
    data = sample_workspace(TODAY)
    preview = preview_workspace(db, data)
    assert db.read_bytes() == before
    import_workspace(db, data, preview)
    assert any(t.id == ident and t.title == 'Keep me' for t in list_tasks(db))
    assert any(e.title == 'Keep appointment' for e in load_snapshot(db).events)


def test_stale_preview_and_modified_file(tmp_path):
    db = tmp_path / 'db.sqlite'
    initialize_database(db)
    data = payload(tasks=[{'id':'one','title':'One'}])
    preview = preview_workspace(db, data)
    with pytest.raises(StaleProposalError, match='File changed'):
        import_workspace(db, data+b' ', preview)
    create_quick_task(db, TaskDraft('Added after preview'))
    before = db.read_bytes()
    with pytest.raises(StaleProposalError, match='Workspace changed'):
        import_workspace(db, data, preview)
    assert db.read_bytes() == before
    assert [t.title for t in list_tasks(db)] == ['Added after preview']


def test_preference_conflict_can_be_skipped(tmp_path):
    db = tmp_path / 'db.sqlite'
    initialize_database(db)
    profile = StudyDNA('Existing name', 'evening')
    save_study_dna(db, profile)
    data = sample_workspace(TODAY)
    before = db.read_bytes()
    with pytest.raises(ValueError, match='Study DNA differs'):
        preview_workspace(db, data)
    assert db.read_bytes() == before
    preview = preview_workspace(db, data, include_preferences=False)
    import_workspace(db, data, preview)
    assert load_study_dna(db) == profile
    assert not load_snapshot(db).budgets


def test_cycle_and_overlap_never_write(tmp_path):
    db = tmp_path / 'db.sqlite'
    initialize_database(db)
    before = db.read_bytes()
    cyclic = payload(tasks=[{'id':'a','title':'A','depends_on':['b']}, {'id':'b','title':'B','depends_on':['a']}])
    with pytest.raises(ValueError, match='Circular'):
        preview_workspace(db, cyclic)
    assert db.read_bytes() == before
    events = [{'title':title,'date':'2026-12-03','start':'10:00','end':'11:00'} for title in ['A','B']]
    with pytest.raises(ValueError, match='overlap'):
        preview_workspace(db, payload(events=events))
    assert db.read_bytes() == before


def test_event_conflict_with_saved_calendar(tmp_path):
    db = tmp_path / 'db.sqlite'
    add_fixed_event(db, 'Existing', TODAY, 600, 720)
    data = payload(tasks=[{'id':'a','title':'New task'}], events=[{'title':'Conflict','date':TODAY.isoformat(),'start':'11:00','end':'12:00'}])
    before = db.read_bytes()
    with pytest.raises(ValueError, match='Overlaps a fixed commitment'):
        preview_workspace(db, data)
    assert db.read_bytes() == before
    assert not list_tasks(db)


@pytest.mark.parametrize('bad', [
    b'{"version":1,"version":1}', b'{"version":2}', b'{"version":1,"unknown":[]}',
    payload(tasks=[{'id':'a','title':'A','priority':'urgent'}]),
    payload(tasks=[{'id':'a','title':'A','deadline_time':'12:00'}]),
    payload(tasks=[{'id':'a','title':'A','depends_on':['missing']}]),
    payload(tasks=[{'id':'a','title':'A','kind':'todo','schedule':True}]),
    payload(study_days=[{'date':'2026-12-01','minutes':300,'start':'10:00','end':'11:00'}]),
    payload(events=[{'title':'A','date':'2026-12-01','start':'12:00','end':'11:00'}]),
    payload(study_dna={'concentration':'invalid'}),
    payload(study_break_minutes=True),
])
def test_bad_data_rejected(bad):
    with pytest.raises(ValueError):
        parse_workspace(bad)


def test_accepted_session_conflict(tmp_path):
    db = tmp_path / 'db.sqlite'
    task_id = create_quick_task(db, TaskDraft('Existing study', 'Study', None, 2, 60))
    step = linked_step_ids(db)[task_id]
    # Model an already accepted block on a far-future date, independent of system time.
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("INSERT INTO time_windows(day,start_minute,end_minute) VALUES ('2099-12-01',540,900)")
        conn.execute("INSERT INTO scheduled_sessions(step_id,day,start_minute,end_minute) VALUES (?,'2099-12-01',600,660)",(step,))
    before = db.read_bytes()
    with pytest.raises(ValueError, match='Overlaps accepted study'):
        preview_workspace(db, payload(events=[{'title':'Conflict','date':'2099-12-01','start':'10:30','end':'11:30'}]))
    with pytest.raises(ValueError, match='invalidate accepted'):
        preview_workspace(db, payload(study_days=[{'date':'2099-12-01','minutes':0,'start':'09:00','end':'15:00'}]))
    assert db.read_bytes() == before


def test_ui_requires_preview_before_commit(tmp_path, monkeypatch):
    import importlib.util
    import sys
    from pathlib import Path
    from unittest.mock import MagicMock

    db = tmp_path / 'db.sqlite'
    initialize_database(db)
    ui = MagicMock()
    ui.session_state = {}
    ui.checkbox.return_value = True
    ui.file_uploader.return_value.getvalue.return_value = payload(tasks=[{'id':'one','title':'One'}])
    spec = importlib.util.spec_from_file_location('workspace_import_ui_test', Path(__file__).parents[1] / 'workspace/views/workspace_import.py')
    module = importlib.util.module_from_spec(spec)
    with monkeypatch.context() as context:
        context.setitem(sys.modules, 'streamlit', ui)
        spec.loader.exec_module(module)
    ui.button.side_effect = lambda *a, **k: k['key'] == 'workspace_import_confirm'
    module.render_workspace_import(db)
    assert not list_tasks(db)
    ui.button.side_effect = lambda *a, **k: k['key'] == 'workspace_import_preview_button'
    module.render_workspace_import(db)
    assert not list_tasks(db)
    assert 'workspace_import_preview' in ui.session_state
    ui.button.side_effect = lambda *a, **k: k['key'] == 'workspace_import_confirm'
    module.render_workspace_import(db)
    assert [t.title for t in list_tasks(db)] == ['One']
    assert 'workspace_import_preview' not in ui.session_state
    ui.rerun.assert_called_once()
    ui.download_button.assert_not_called()
