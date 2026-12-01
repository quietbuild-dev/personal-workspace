# Workspace JSON import (version 1)

In Calendar > Calendar tools > Import workspace (.json), choose a JSON file,
optionally include study preferences, preview, and confirm.
The existing .ics importer remains unchanged. This format is for new planning
inputs, not full database backup/restore. Imported tasks start pending;
accepted study sessions, completed history and existing records are not replaced.
Generate a study plan using the normal planner after importing.

## Format

```json
{
  "version": 1,
  "tasks": [
    {
      "id": "outline",
      "title": "Write outline",
      "category": "Software Engineering",
      "deadline": "2026-12-05",
      "deadline_time": "18:00",
      "priority": "high",
      "estimate_minutes": 90,
      "subtasks": ["Review requirements", "Draft outline"]
    },
    {
      "id": "review",
      "title": "Review outline",
      "deadline": "2026-12-06",
      "depends_on": ["outline"]
    },
    {"id": "email", "kind": "todo", "title": "Reply to email"}
  ],
  "events": [
    {"title": "Lecture", "date": "2026-12-03", "start": "09:00",
     "end": "10:30", "category": "Lecture", "notes": "Room 101"}
  ],
  "study_days": [
    {"date": "2026-12-03", "minutes": 180, "start": "10:00", "end": "19:00"}
  ],
  "study_dna": {
    "concentration": "midday", "session_length": "balanced",
    "distribution": "steady", "flexibility": "moderate"
  },
  "study_break_minutes": 5
}
```

Only `version` and at least one piece of planning data are required. Dates are
local `YYYY-MM-DD`; times are local `HH:MM` (24:00 only as an interval end).
Task IDs are file-local identifiers, never database IDs. Each task needs an ID
and title. Optional `kind` is `task` (default) or `todo`; `schedule` defaults to
true for tasks and false for to-dos. Priorities are low, medium, high. Deadline
may be omitted or null; deadline_time requires a date. Task estimates default
to 60 minutes (15 for to-dos), and must be positive integers. `subtasks` are
checklist items; `tracking` is time, manual or checklist (default checklist if
subtasks exist, otherwise time). `must_finish` optionally overrides the normal
required-task default. To-dos have no study blocks or checklists. `depends_on`
uses IDs in the same file only; missing IDs and cycles are rejected. Categories
are saved with the existing category color mechanism. Optional `study_dna`
fields use the existing StudyDNA values; `name` is optional. Breaks are 0, 5,
10 or 15 minutes. Daily budgets are 0–840 minutes and must fit the stated range.

Preview uses a temporary SQLite copy. Confirmation rechecks a fingerprint of
the saved workspace and commits all rows in a single transaction. Duplicate
tasks (same case-insensitive title/category/date), duplicate/overlapping events,
invalid dependencies and conflicts with saved study are rejected. Different
existing preferences are not overwritten: omit them or uncheck the preference
option. There is no partial import, no automatic scheduling and no history
import. Files are limited to 1.5 MB and 200 items in each list. Unknown fields
and duplicate JSON keys are rejected.
