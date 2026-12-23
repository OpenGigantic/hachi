"""TasksView: work-queue table with lifecycle tabs for the Hachi Cockpit.

Displays active and failed tasks under tabbed lifecycle views. Columns:
state · kind · label · owner · age · retry. The right inspector shows full
task detail including error message for failed tasks.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar, Literal

from hachi.client.models import TaskRow
from hachi.core.display import EMPTY_VALUE
from hachi.tui.cockpit.views.row_filter import FilterableView
from hachi.tui.cockpit.views.table import (
    CockpitTable,
    InspectorAction,
    InspectorField,
    TableCell,
    TableColumn,
    TableContent,
    TableRow,
    TableTab,
)
from hachi.tui.theme import DANGER, FOREGROUND, MUTED, status_color, status_word

if TYPE_CHECKING:
    from textual.app import ComposeResult
    from textual.widget import Widget

    from hachi.client.models import Routine
    from hachi.tui.cockpit.data import CockpitData

_DIM = "#6E6A74"

# Lifecycle tab labels in display order.
_TAB_LABELS: list[str] = ["active", "scheduled", "completed", "failed", "paused", "blocked"]

TabLabel = Literal["active", "scheduled", "completed", "failed", "paused", "blocked"]


def _task_inspector(task: TaskRow) -> tuple[list[InspectorField], list[InspectorAction], str]:
    """Build inspector fields + actions for a single TaskRow."""
    color = status_color(task.status)
    # The em dash marks an empty value in the inspector.
    fields: list[InspectorField] = [
        InspectorField(line=True, value=task.title, color=FOREGROUND),
        InspectorField(divider=True),
        InspectorField(row=True, label="id", value=task.id, color=_DIM),
        InspectorField(row=True, label="state", value=status_word(task.status), color=color),
        InspectorField(row=True, label="kind", value=task.meta or EMPTY_VALUE, color=MUTED),
        InspectorField(divider=True),
        InspectorField(row=True, label="when", value=task.when or EMPTY_VALUE, color=MUTED),
    ]
    if task.error:
        fields.append(InspectorField(divider=True))
        fields.append(InspectorField(line=True, value=task.error, color=DANGER))

    return fields, [], f"task · {task.title[:24]}"


def _from_routine(routine: Routine) -> TaskRow:
    """Return a scheduled routine as a row of the work queue."""
    return TaskRow(
        id=routine.id,
        title=routine.title,
        status="on-watch",
        progress=0.0,
        spent=0.0,
        meta=routine.schedule,
        when=routine.next,
        error="",
    )


class TasksView(FilterableView):
    """Work-queue table with lifecycle tabs (isTable view).

    Columns: state · kind · label · owner · age · retry.
    Tabs: active · scheduled · completed · failed · paused · blocked.
    Data source: ``CockpitData.active_tasks()``, ``failed_tasks()``, and ``routines()``.
    Inspector: full task detail with error line for failed tasks.
    """

    view_id: ClassVar[str] = "tasks"

    DEFAULT_CSS = """
    TasksView {
        height: 1fr;
        width: 1fr;
    }
    """

    def __init__(
        self,
        *children: Widget,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
        disabled: bool = False,
        markup: bool = True,
    ) -> None:
        super().__init__(
            *children, name=name, id=id, classes=classes, disabled=disabled, markup=markup
        )
        self._active: list[TaskRow] = []
        self._failed: list[TaskRow] = []
        self._routines: list[Routine] = []
        self._active_tab: str = "active"
        self._data: CockpitData | None = None

    def compose(self) -> ComposeResult:
        """Yield the reusable table widget."""
        yield CockpitTable(id="tasks-table")

    def populate(self, data: CockpitData) -> None:
        """Load task rows from *data* and render the table."""
        self._data = data
        self._active = data.active_tasks()
        self._failed = data.failed_tasks()
        self._routines = data.routines()
        self._rebuild()

    def _visible_rows(self) -> list[TaskRow]:
        """Return the rows of the active tab that the filter lets through."""
        return self._filtered(self._tab_rows())

    def _tab_rows(self) -> list[TaskRow]:
        """Return the rows appropriate for the currently active tab."""
        tab = self._active_tab
        if tab == "active":
            return [t for t in self._active if t.status in ("working", "on-watch")]
        if tab == "failed":
            return self._failed
        if tab == "blocked":
            return [t for t in self._active if t.status == "blocked"]
        if tab == "completed":
            return [t for t in self._active if t.status == "done"]
        return [_from_routine(r) for r in self._routines if r.paused == (tab == "paused")]

    def next_tab(self) -> None:
        """Show the next tab (key: right)."""
        self._show_tab(1)

    def previous_tab(self) -> None:
        """Show the previous tab (key: left)."""
        self._show_tab(-1)

    def _show_tab(self, step: int) -> None:
        index = _TAB_LABELS.index(self._active_tab) + step
        self._active_tab = _TAB_LABELS[index % len(_TAB_LABELS)]
        self._rebuild()

    def _build_tabs(self) -> list[TableTab]:
        """Build the lifecycle tab list, marking the active one."""
        return [TableTab(label=lbl, active=(lbl == self._active_tab)) for lbl in _TAB_LABELS]

    def _build_rows(self, tasks: list[TaskRow]) -> list[TableRow]:
        """Convert TaskRow list to TableRow list."""
        rows: list[TableRow] = []
        for task in tasks:
            color = status_color(task.status)
            rows.append(
                TableRow(
                    cells=[
                        TableCell(status_word(task.status), color=color),
                        TableCell(task.meta or EMPTY_VALUE, color=MUTED),
                        TableCell(task.title, color=FOREGROUND),
                        TableCell(EMPTY_VALUE, color=_DIM),  # owner (not in model)
                        TableCell(task.when, color=MUTED),
                        TableCell(EMPTY_VALUE, color=_DIM, align="right"),  # not in model
                    ],
                    accent_color=color,
                )
            )
        return rows

    def _inspector_for_index(
        self, tasks: list[TaskRow], idx: int
    ) -> tuple[list[InspectorField], list[InspectorAction], str]:
        """Return inspector data for the row at *idx*."""
        if not tasks:
            return [], [], "task · detail"
        idx = max(0, min(idx, len(tasks) - 1))
        return _task_inspector(tasks[idx])

    def _rebuild(self) -> None:
        """Build columns, rows, tabs and inspector then call table.load()."""
        table = self.query_one(CockpitTable)
        tasks = self._visible_rows()
        columns = [
            TableColumn("state", 10),
            TableColumn("kind", 14),
            TableColumn("label", grow=True),
            TableColumn("owner", 10),
            TableColumn("age", 10),
            TableColumn("retry", 6, align="right"),
        ]
        rows = self._build_rows(tasks)
        tabs = self._build_tabs()
        fields, actions, title = self._inspector_for_index(tasks, table.selected_index)
        table.load(
            TableContent(
                columns=columns,
                rows=rows,
                inspector_fields=fields,
                inspector_actions=actions,
                inspector_title=title,
                tabs=tabs,
                countdown=self._filter_note,
                empty_text=f"no {self._active_tab} tasks",
            )
        )

    def move_selection(self, delta: int) -> None:
        """Move table selection and rebuild the inspector for the new row."""
        self.query_one(CockpitTable).move_selection(delta)
        self._rebuild()

    def toggle_inspector(self) -> None:
        """Show/hide the task detail inspector panel."""
        self.query_one(CockpitTable).toggle_inspector()
