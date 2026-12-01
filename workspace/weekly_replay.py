"""Compare a preserved weekly planning baseline with recorded study time."""

from dataclasses import dataclass
from datetime import date, timedelta

from workspace.advanced_planner import PlannerSnapshot, week_bounds


@dataclass(frozen=True)
class ReplayDay:
    day: date
    booked_minutes: int
    finished_minutes: int
    missed_minutes: int
    remaining_booked_minutes: int


@dataclass(frozen=True)
class ReplaySubject:
    name: str
    booked_minutes: int
    finished_minutes: int


@dataclass(frozen=True)
class WeeklyReplay:
    monday: date
    sunday: date
    days: tuple[ReplayDay, ...]
    subjects: tuple[ReplaySubject, ...]
    baseline_source: str = "current"
    legacy_minutes: int = 0

    @property
    def booked_minutes(self) -> int:
        return sum(item.booked_minutes for item in self.days)

    @property
    def finished_minutes(self) -> int:
        return sum(item.finished_minutes for item in self.days)

    @property
    def missed_minutes(self) -> int:
        return sum(item.missed_minutes for item in self.days)

    @property
    def pending_minutes(self) -> int:
        return sum(item.remaining_booked_minutes for item in self.days)


def weekly_replay(snapshot: PlannerSnapshot, week_of: date) -> WeeklyReplay:
    if type(week_of) is not date:
        raise ValueError("Choose a valid week.")
    monday, sunday = week_bounds(week_of)
    steps = {step.id: step for step in snapshot.steps}
    sessions = [s for s in snapshot.sessions if monday <= s.day <= sunday]
    baseline = next((b for b in snapshot.replay_baselines if b.monday == monday), None)
    task_names = {step.task_id: step.task_title for step in snapshot.steps}
    def task_for(session):
        step = steps.get(session.step_id)
        return (step.task_id, step.task_title) if step else (-session.step_id, "Deleted task")

    bookings = baseline.bookings if baseline else tuple(
        (s.day, *task_for(s), s.end - s.start) for s in sessions
    )
    days: list[ReplayDay] = []
    for offset in range(7):
        day = monday + timedelta(days=offset)
        rows = [s for s in sessions if s.day == day]
        days.append(ReplayDay(
            day=day,
            booked_minutes=sum(minutes for d, _, _, minutes in bookings if d == day),
            finished_minutes=sum(s.actual_minutes for s in rows if s.status == "done"),
            missed_minutes=sum(s.end - s.start for s in rows if s.status == "missed"),
            remaining_booked_minutes=sum(s.end - s.start for s in rows if s.status == "planned"),
        ))
    groups: dict[int, list] = {}
    for _, task_id, title, minutes in bookings:
        counters = groups.setdefault(task_id, [task_names.get(task_id, title), 0, 0])
        counters[1] += minutes
    for s in sessions:
        if s.status != "done":
            continue
        task_id, title = task_for(s)
        counters = groups.setdefault(task_id, [title, 0, 0])
        counters[2] += s.actual_minutes
    subjects = tuple(
        ReplaySubject(title, planned, actual)
        for title, planned, actual in sorted(groups.values(), key=lambda it: (-it[1], it[0]))
    )
    legacy = sum(s.actual_minutes for s in sessions
                 if s.status == "done" and s.work_completed_minutes is None)
    return WeeklyReplay(monday, sunday, tuple(days), subjects,
                        baseline.source if baseline else "current", legacy)


def completed_tasks_in_week(tasks, monday: date, sunday: date) -> int:
    """Count only tasks with real completion timestamps in the requested week."""
    return sum(
        task.status == "completed"
        and task.completed_at is not None
        and monday
        <= (
            task.completed_at.astimezone().date()
            if task.completed_at.tzinfo
            else task.completed_at.date()
        )
        <= sunday
        for task in tasks
    )
