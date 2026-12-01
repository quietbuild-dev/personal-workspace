"""Explicit preview and confirmation for the additive workspace JSON format."""
import hashlib
import logging
import sqlite3

import streamlit as st

from workspace.advanced_planner import format_time
from workspace.workspace_import import import_workspace, preview_workspace


def render_workspace_import(db_path) -> None:
    with st.expander("Import workspace (.json)", expanded=False, icon=":material/upload_file:"):
        st.caption("Bring in tasks, to-dos, deadlines, commitments, dependencies and study preferences together.")
        file = st.file_uploader("Choose workspace JSON", type=["json"], key="workspace_import_file")
        if file is None:
            st.session_state.pop("workspace_import_preview", None)
            return
        payload = file.getvalue()
        include = st.checkbox("Include study preferences and daily study budgets", value=True,
                              key="workspace_import_preferences")
        signature = (hashlib.sha256(payload).hexdigest(), include)
        state = st.session_state.get("workspace_import_preview")
        if state is not None and state[0] != signature:
            st.session_state.pop("workspace_import_preview", None)
            state = None
        if st.button("Preview import", key="workspace_import_preview_button"):
            st.session_state.pop("workspace_import_preview", None)
            state = None
            try:
                preview = preview_workspace(db_path, payload, include_preferences=include)
            except ValueError as error:
                st.error(str(error))
            except (OSError, sqlite3.Error):
                logging.exception("Workspace preview failed")
                st.error("Could not preview the file. No data was imported.")
            else:
                state = (signature, preview)
                st.session_state["workspace_import_preview"] = state
        if state is None:
            st.caption("Existing records are preserved. Duplicate tasks, overlapping events and conflicting preferences are rejected.")
            return
        preview = state[1]
        data = preview.data
        todo_count = sum(t.todo for t in data.tasks)
        st.success(f"Ready: {len(data.tasks)-todo_count} tasks · {todo_count} to-dos · {len(data.events)} events")
        st.caption(f"{sum(len(t.subtasks) for t in data.tasks)} subtasks · {sum(len(t.prerequisites) for t in data.tasks)} dependencies · {len(data.days) if include else 0} study days")
        if include and data.dna is not None:
            st.caption(f"Study DNA: {data.dna.concentration} · {data.dna.session_length} · {data.dna.distribution} · {data.dna.flexibility}")
        if include and data.breaks is not None:
            st.caption(f"Study breaks: {data.breaks} min")
        for task in data.tasks[:10]:
            d = task.draft
            due = d.deadline.strftime("%d %b") if d.deadline else "No deadline"
            if task.due is not None:
                due += " " + format_time(task.due)
            st.caption(f"{d.title} · {due} · {['Low','Medium','High'][d.priority-1]} · {'To-do' if task.todo else str(d.estimate_minutes)+' min'}")
        for event in data.events[:10]:
            e = event.event
            st.caption(f"{e.day:%d %b} · {format_time(e.start)}–{format_time(e.end)} · {e.title}")
        if len(data.tasks) > 10 or len(data.events) > 10:
            st.caption("Showing the first 10 items of each type; all validated items will be imported.")
        if include:
            for day in data.days[:10]:
                st.caption(f"{day.day:%d %b} · {day.minutes} min budget · {format_time(day.start)}–{format_time(day.end)}")
            if len(data.days) > 10:
                st.caption(f"+{len(data.days)-10} additional study days")
        st.caption("New tasks start open. No accepted study blocks or recorded history are imported. Generate a plan after import.")
        if st.button("Import workspace", type="primary", key="workspace_import_confirm"):
            try:
                import_workspace(db_path, payload, preview)
            except ValueError as error:
                st.session_state.pop("workspace_import_preview", None)
                st.error(str(error))
            except (OSError, sqlite3.Error):
                logging.exception("Workspace import failed")
                st.session_state.pop("workspace_import_preview", None)
                st.error("Import failed and was rolled back.")
            else:
                st.session_state.pop("workspace_import_preview", None)
                st.session_state["calendar_message"] = "Workspace imported. Your existing records were preserved."
                st.rerun()
