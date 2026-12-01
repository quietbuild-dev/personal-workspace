"""Versioned, additive JSON import. Preview on an isolated copy; commit atomically.

This is a planning-data interchange format, not a backup or schedule replay format.
Existing task IDs, accepted sessions, history and preferences are never overwritten.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from workspace.advanced_planner import accepted_conflicts
from workspace.advanced_repository import (
    StaleProposalError, _connect, _event_category_choice, _fetch_snapshot,
    _valid_interval, _valid_event_notes, _valid_title,
)
from workspace.calendar_import import ImportedEvent, eligibility
from workspace.categories import _save, _setup
from workspace.dependencies import dependency_context
from workspace.models import TaskDraft
from workspace.quick_tasks import _validate_due_time, _write_due_time, initialize_quick_tasks
from workspace.study_dna import StudyDNA, _schema as dna_schema
from workspace.task_modes import initialize_task_modes
from workspace.task_progress import initialize_progress
from workspace.study_breaks import BREAK_OPTIONS

MAX_BYTES = 1_500_000
MAX_ITEMS = 200


@dataclass(frozen=True)
class TaskInput:
    key: str
    draft: TaskDraft
    due: int | None
    todo: bool
    schedule: bool
    subtasks: tuple[str, ...]
    prerequisites: tuple[str, ...]
    tracking: str
    must_finish: bool | None


@dataclass(frozen=True)
class EventInput:
    event: ImportedEvent
    category: str
    notes: str


@dataclass(frozen=True)
class DayInput:
    day: date
    minutes: int
    start: int
    end: int


@dataclass(frozen=True)
class WorkspaceInput:
    tasks: tuple[TaskInput, ...]
    events: tuple[EventInput, ...]
    days: tuple[DayInput, ...]
    dna: StudyDNA | None
    breaks: int | None


@dataclass(frozen=True)
class WorkspacePreview:
    data: WorkspaceInput
    payload_hash: str
    fingerprint: str
    include_preferences: bool


def _object(value, allowed, required=()):
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object.")
    unknown = set(value) - set(allowed)
    missing = set(required) - set(value)
    if unknown or missing:
        raise ValueError(f"Unknown fields: {sorted(unknown)}; missing fields: {sorted(missing)}.")
    return value


def _array(value, label):
    if not isinstance(value, list) or len(value) > MAX_ITEMS:
        raise ValueError(f"{label} must be a list of at most {MAX_ITEMS} entries.")
    return value


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Repeated JSON field: {key}.")
        result[key] = value
    return result


def _boolean(value, label):
    if type(value) is not bool:
        raise ValueError(f"{label} must be true or false.")
    return value


def _date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("Dates must use YYYY-MM-DD.")
    return date.fromisoformat(value)


def _clock(value, *, end=False):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{2}:[0-9]{2}", value):
        raise ValueError("Times must use HH:MM.")
    h, m = map(int, value.split(":"))
    if not (0 <= h < 24 and 0 <= m < 60) and not (end and h == 24 and m == 0):
        raise ValueError("Invalid clock time.")
    return h * 60 + m


def _category(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 40 or any(ord(c) < 32 for c in value):
        raise ValueError("Category names must be 1–40 characters.")
    return value.strip()


def _key(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
        raise ValueError("Task IDs must use 1–64 letters, numbers, underscores or hyphens.")
    return value


def parse_workspace(payload: bytes) -> WorkspaceInput:
    if not isinstance(payload, bytes) or not payload or len(payload) > MAX_BYTES:
        raise ValueError("Choose a nonempty JSON file no larger than 1.5 MB.")
    try:
        raw = json.loads(payload.decode("utf-8-sig"), object_pairs_hook=_unique_pairs)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("Choose a valid UTF-8 workspace JSON file.") from error
    root = _object(raw, ("version", "tasks", "events", "study_days", "study_dna", "study_break_minutes"), ("version",))
    if type(root["version"]) is not int or root["version"] != 1:
        raise ValueError("Unsupported workspace format. Expected version 1.")
    tasks = []
    for item in _array(root.get("tasks", []), "Tasks"):
        t = _object(item, ("id", "title", "category", "deadline", "deadline_time", "priority",
                           "estimate_minutes", "kind", "schedule", "subtasks", "depends_on",
                           "tracking", "must_finish"), ("id", "title"))
        kind = t.get("kind", "task")
        if kind not in ("task", "todo"):
            raise ValueError("Task kind must be task or todo.")
        todo = kind == "todo"
        priority = t.get("priority", "medium")
        if not isinstance(priority, str) or priority.lower() not in ("low", "medium", "high"):
            raise ValueError("Priority must be low, medium or high.")
        draft = TaskDraft(t["title"], _category(t.get("category", "Personal")),
                          _date(t["deadline"]) if t.get("deadline") is not None else None,
                          {"low": 1, "medium": 2, "high": 3}[priority.lower()],
                          t.get("estimate_minutes", 15 if todo else 60))
        if draft.estimate_minutes > 100000:
            raise ValueError("Task estimates cannot exceed 100000 minutes.")
        due = _clock(t["deadline_time"]) if t.get("deadline_time") is not None else None
        _validate_due_time(draft, due)
        schedule = _boolean(t.get("schedule", not todo), "Schedule")
        subtasks = tuple(_valid_title(x) for x in _array(t.get("subtasks", []), "Subtasks"))
        deps = tuple(_key(x) for x in _array(t.get("depends_on", []), "Dependencies"))
        tracking = t.get("tracking", "checklist" if subtasks else "time")
        if tracking not in ("time", "manual", "checklist"):
            raise ValueError("Tracking must be time, manual or checklist.")
        if todo and (schedule or subtasks or "tracking" in t):
            raise ValueError("A to-do cannot have scheduled work, tracking or subtasks; use kind task.")
        if tracking == "checklist" and not subtasks:
            raise ValueError("Checklist tracking requires at least one subtask.")
        required = _boolean(t["must_finish"], "Must finish") if "must_finish" in t else None
        tasks.append(TaskInput(_key(t["id"]), draft, due, todo, schedule, subtasks, deps, tracking, required))
    keys = {t.key for t in tasks}
    if len(keys) != len(tasks):
        raise ValueError("Task IDs must be unique within the file.")
    for t in tasks:
        if not set(t.prerequisites) <= keys or len(set(t.prerequisites)) != len(t.prerequisites) or t.key in t.prerequisites:
            raise ValueError(f"Invalid dependencies for {t.draft.title}. Use unique IDs from this file.")
    events = []
    for i, item in enumerate(_array(root.get("events", []), "Events")):
        e = _object(item, ("title", "date", "start", "end", "category", "notes"), ("title", "date", "start", "end"))
        day, start, end = _date(e["date"]), _clock(e["start"]), _clock(e["end"], end=True)
        _valid_interval(day, start, end)
        events.append(EventInput(ImportedEvent(str(i), _valid_title(e["title"]), day, start, end),
                                 _category(e.get("category", "Appointment")), _valid_event_notes(e.get("notes", ""))))
    days = []
    for item in _array(root.get("study_days", []), "Study days"):
        d = _object(item, ("date", "minutes", "start", "end"), ("date", "minutes", "start", "end"))
        day, start, end = _date(d["date"]), _clock(d["start"]), _clock(d["end"], end=True)
        _valid_interval(day, start, end)
        minutes = d["minutes"]
        if type(minutes) is not int or not 0 <= minutes <= min(840, end - start):
            raise ValueError("Study budgets must be 0–840 minutes and fit within the chosen time range.")
        days.append(DayInput(day, minutes, start, end))
    if len({d.day for d in days}) != len(days):
        raise ValueError("Each study day may occur only once.")
    dna = None
    if "study_dna" in root:
        values = _object(root["study_dna"], ("name", "concentration", "session_length", "distribution", "flexibility"))
        if any(not isinstance(v, str) for v in values.values()):
            raise ValueError("Study DNA fields must be strings.")
        dna = StudyDNA(**values)
    breaks = root.get("study_break_minutes")
    if "study_break_minutes" in root and (type(breaks) is not int or breaks not in BREAK_OPTIONS):
        raise ValueError("Break length must be 0, 5, 10 or 15 minutes.")
    if not (tasks or events or days or dna is not None or breaks is not None):
        raise ValueError("The file contains no planning data.")
    return WorkspaceInput(tuple(tasks), tuple(events), tuple(days), dna, breaks)


def _prepare(db):
    # Existing app migrations are additive; preview runs these only on its copy.
    initialize_quick_tasks(db)
    initialize_task_modes(db)
    initialize_progress(db)
    with closing(_connect(db)) as conn, conn:
        dna_schema(conn)
        _setup(conn)


def _template_schema(folder):
    template = Path(folder) / "schema.db"
    _prepare(template)
    with closing(_connect(template)) as conn:
        return tuple(conn.execute(
            "SELECT name,sql FROM sqlite_master WHERE type IN ('table','index') "
            "AND sql IS NOT NULL AND name NOT LIKE 'sqlite_%' ORDER BY rowid"
        ))


def _ensure_schema(conn, schema):
    # Use only trusted DDL generated by the app's own initializers, never by JSON.
    # SQLite DDL is transactional when executed individually (not executescript).
    existing = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
    for name, sql in schema:
        if name not in existing:
            conn.execute(sql)
    conn.execute("INSERT OR IGNORE INTO task_categories(name) SELECT DISTINCT category FROM tasks")
    conn.executemany("INSERT OR IGNORE INTO task_categories(name) VALUES (?)",
                     [(name,) for name in ("University", "Personal", "Home", "Work", "Social", "Exercise")])
    _setup(conn)


def _fingerprint(conn):
    # Include preferences, category metadata and all other saved rows, not just planner inputs.
    digest = hashlib.sha256()
    for line in conn.iterdump():
        digest.update(line.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _insert_preference(conn, table, columns, values, label):
    # All identifiers are internal constants, never supplied by the uploaded file.
    old = conn.execute(f"SELECT {','.join(columns)} FROM {table} WHERE {columns[0]}=?", (values[0],)).fetchone()
    if old is not None:
        if tuple(old) != tuple(values):
            raise ValueError(f"Existing {label} differs. Uncheck study preferences to preserve yours.")
        return
    conn.execute(f"INSERT INTO {table}({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})", values)


def _write(conn, data, include_preferences):
    before = _fetch_snapshot(conn)
    now = datetime.now()
    existing = {(r[0].strip().casefold(), r[1].strip().casefold(), r[2])
                for r in conn.execute("SELECT title,category,deadline FROM tasks")}
    ids = {}
    for t in data.tasks:
        d = t.draft
        day = d.deadline.isoformat() if d.deadline else None
        key = (d.title.casefold(), d.category.casefold(), day)
        if key in existing:
            raise ValueError(f"Task already exists: {d.title}. Remove duplicates from the file before importing.")
        existing.add(key)
        category = _save(conn, d.category)
        conn.execute("INSERT OR IGNORE INTO task_categories(name) VALUES (?)", (category,))
        task_id = conn.execute(
            "INSERT INTO tasks(title,category,deadline,priority,estimate_minutes,remaining_minutes,status,created_at,completed_at) "
            "VALUES (?,?,?,?,?,?,'pending',?,NULL)",
            (d.title, category, day, d.priority, d.estimate_minutes, d.estimate_minutes, datetime.now(timezone.utc).isoformat()),
        ).lastrowid
        ids[t.key] = task_id
        _write_due_time(conn, task_id, t.due)
        conn.execute("INSERT INTO task_display_modes(task_id,mode) VALUES (?,?)", (task_id, "simple" if t.todo else "progress"))
        if not t.todo:
            conn.execute("INSERT INTO task_progress_preferences(task_id,mode,manual_percent) VALUES (?,?,0)", (task_id, t.tracking))
        if t.schedule:
            step_id = conn.execute(
                "INSERT INTO study_steps(task_id,title,kind,estimate_minutes,remaining_minutes,checked) VALUES (?,'Focus time','timed',?,?,0)",
                (task_id, d.estimate_minutes, d.estimate_minutes),
            ).lastrowid
            conn.execute("INSERT INTO quick_task_links(task_id,step_id) VALUES (?,?)", (task_id, step_id))
        for title in t.subtasks:
            conn.execute("INSERT INTO study_steps(task_id,title,kind,estimate_minutes,remaining_minutes,checked) VALUES (?,?,'checklist',0,0,0)", (task_id, title))
        if t.must_finish is not None:
            conn.execute("INSERT INTO task_requirement(task_id,must_finish) VALUES (?,?)", (task_id, int(t.must_finish)))
    for t in data.tasks:
        conn.executemany("INSERT INTO task_dependencies(task_id,prerequisite_id) VALUES (?,?)",
                         [(ids[t.key], ids[p]) for p in t.prerequisites])
    for index, e in enumerate(data.events):
        event = e.event
        status = eligibility(before, event, frozenset())
        if status != "Ready":
            raise ValueError(f"Cannot import {event.title}: {status}.")
        for other in data.events[:index]:
            second = other.event
            if second.day == event.day and second.start < event.end and event.start < second.end:
                raise ValueError(f"Events overlap: {second.title} and {event.title}.")
        category = _save(conn, e.category)
        stored, override = _event_category_choice(conn, category)
        event_id = conn.execute("INSERT INTO fixed_events(title,day,start_minute,end_minute) VALUES (?,?,?,?)",
                                (event.title, event.day.isoformat(), event.start, event.end)).lastrowid
        conn.execute("INSERT INTO fixed_event_kinds(event_id,kind) VALUES (?,?)", (event_id, stored))
        if override:
            conn.execute("INSERT INTO event_category_overrides(event_id,category) VALUES (?,?)", (event_id, override))
        if e.notes:
            conn.execute("INSERT INTO fixed_event_notes(event_id,notes) VALUES (?,?)", (event_id, e.notes))
    if include_preferences:
        for d in data.days:
            day = d.day.isoformat()
            _insert_preference(conn, "day_study_budgets", ("day", "minutes"), (day, d.minutes), f"study budget for {day}")
            _insert_preference(conn, "day_focus_preferences", ("day", "start_minute", "end_minute"), (day, d.start, d.end), f"focus hours for {day}")
        if data.dna is not None:
            d = data.dna
            _insert_preference(conn, "study_dna", ("id", "display_name", "concentration", "session_length", "distribution", "flexibility"),
                               (1, d.name, d.concentration, d.session_length, d.distribution, d.flexibility), "Study DNA")
        if data.breaks is not None:
            _insert_preference(conn, "study_break_preferences", ("singleton", "minutes"), (1, data.breaks), "study break preference")
    after = _fetch_snapshot(conn)
    dependency_context(after)
    if set(accepted_conflicts(after, now)) - set(accepted_conflicts(before, now)):
        raise ValueError("Imported data would invalidate accepted study sessions. Review the calendar or skip imported preferences.")


def preview_workspace(db_path: Path, payload: bytes, *, include_preferences=True) -> WorkspacePreview:
    data = parse_workspace(payload)
    if not include_preferences and not (data.tasks or data.events):
        raise ValueError("Nothing to import with study preferences excluded.")
    with TemporaryDirectory(prefix="workspace-import-") as folder:
        copy = Path(folder) / "preview.db"
        if db_path.is_file():
            with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as source, closing(sqlite3.connect(copy)) as dest:
                source.backup(dest)
        schema = _template_schema(folder)
        with closing(_connect(copy)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            _ensure_schema(conn, schema)
            fingerprint = _fingerprint(conn)
            _write(conn, data, include_preferences)
    return WorkspacePreview(data, hashlib.sha256(payload).hexdigest(), fingerprint, include_preferences)


def import_workspace(db_path: Path, payload: bytes, preview: WorkspacePreview) -> WorkspaceInput:
    if hashlib.sha256(payload).hexdigest() != preview.payload_hash:
        raise StaleProposalError("File changed. Preview the import again.")
    data = parse_workspace(payload)
    with TemporaryDirectory(prefix="workspace-schema-") as folder:
        schema = _template_schema(folder)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(_connect(db_path)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            _ensure_schema(conn, schema)
            if _fingerprint(conn) != preview.fingerprint:
                raise StaleProposalError("Workspace changed. Preview the import again.")
            _write(conn, data, preview.include_preferences)
    return data


def sample_workspace(today: date | None = None) -> bytes:
    """A fictional student scenario, with dates relative to the local day."""
    today = today or date.today()
    def day(offset):
        return (today + timedelta(days=offset)).isoformat()
    tasks = [
        {"id":"stats", "title":"Statistics problem set", "category":"Statistics", "deadline":day(3), "deadline_time":"18:00", "priority":"high", "estimate_minutes":180, "subtasks":["Solve exercises 1–5", "Check answers", "Submit PDF"]},
        {"id":"swe", "title":"SWE report outline", "category":"Software Engineering", "deadline":day(4), "priority":"high", "estimate_minutes":120, "subtasks":["Outline architecture", "Summarize tests"]},
        {"id":"demo", "title":"Rehearse project demo", "category":"Software Engineering", "deadline":day(6), "priority":"medium", "estimate_minutes":90, "depends_on":["swe"]},
        {"id":"algorithms", "title":"Algorithms exam revision", "category":"Algorithms", "deadline":day(5), "priority":"high", "estimate_minutes":240},
        {"id":"ml", "title":"ML model evaluation exercises", "category":"Machine Learning", "deadline":day(7), "priority":"medium", "estimate_minutes":150},
        {"id":"econ", "title":"Economics reading", "category":"Economics", "deadline":day(8), "priority":"low", "estimate_minutes":90},
        {"id":"email", "kind":"todo", "title":"Email teaching assistant", "category":"Study", "deadline":day(1), "priority":"medium"},
        {"id":"groceries", "kind":"todo", "title":"Buy groceries", "category":"Errands", "deadline":day(2), "priority":"low"},
        {"id":"train", "kind":"todo", "title":"Book a winter train ticket", "category":"Personal", "deadline":day(5), "priority":"medium"},
        {"id":"novel", "kind":"todo", "title":"Choose a novel", "category":"Personal", "priority":"low"},
    ]
    events = [
        (1,"Machine Learning lecture","09:00","10:30","Lecture"), (1,"Lunch with classmates","12:30","13:30","Social"),
        (2,"Statistics lecture","10:30","12:00","Lecture"), (2,"Group project meeting","14:00","15:30","Study"), (2,"Gym","18:00","19:00","Exercise"),
        (3,"Algorithms lecture","09:00","10:30","Lecture"), (3,"Dinner with friends","19:30","21:00","Social"),
        (4,"Grocery shopping","10:00","11:00","Errands"), (4,"Coffee with friends","16:00","17:30","Social"),
        (5,"Family call","12:00","13:00","Personal"), (6,"Software Engineering lab","09:00","11:00","Lecture"), (7,"Pilates","18:00","19:00","Exercise"),
    ]
    data = {"version":1, "tasks":tasks,
            "events":[{"date":day(i),"title":title,"start":start,"end":end,"category":cat} for i,title,start,end,cat in events],
            "study_days":[{"date":day(i),"minutes":120 if (today+timedelta(days=i)).weekday() >= 5 else 240,"start":"09:00","end":"19:00"} for i in range(1,10)],
            "study_dna":{"name":"","concentration":"midday","session_length":"balanced","distribution":"steady","flexibility":"moderate"},
            "study_break_minutes":5}
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
