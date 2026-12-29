"""A simulated `core` for the TUI, and the data it returns."""

import queue
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from hdock.core.documents import Problem, Report
from hdock.core.engagements import ActionResult, ShellResult
from hdock.core.files import ROOT, Folder
from hdock.core.images import Image
from hdock.core.inventory import EngagementStatus, State
from hdock.core.metadata import Engagement, Kind, Loaded
from hdock.core.metadata_changes import Current
from hdock.core.metadata_form import Saved
from hdock.core.readiness import ScopeStatus, Validation
from hdock.core.scope import Checked, Scope, Target, TargetType, Window
from hdock.core.workspaces import Archive, Workspace

NOW = datetime.fromisoformat("2026-12-24T16:45:00+01:00")


# What is told about an engagement whose files are complete.
SCOPE = Scope((Target(TargetType.CIDR, "192.0.2.0/24"),), (), Window((), None, None), ())


def engagement(
    engagement_id,
    state=State.STOPPED,
    description="Web practice",
    warning=None,
    kind=Kind.LAB,
    **details,
):
    created_at = datetime.fromisoformat("2026-12-23T18:44:00+01:00")
    if state == State.NO_WORKSPACE:
        return EngagementStatus(engagement_id, state, (), None, None, warning)
    data = Engagement(
        id=engagement_id,
        description=description,
        created_at=created_at,
        image_tag="hdock:light-2026.12.23",
        image_id="sha256:1",
        modes=("light",),
        base_digest="sha256:2",
        image_built_at=created_at,
        kind=kind,
        **details,
    )
    return EngagementStatus(engagement_id, state, ("light",), data, created_at, warning)


def missing(*problems):
    """Problems of an audit that has still to be completed, as (file, field)."""
    return tuple(Problem(file, field, "is required in an audit") for file, field in problems)


def checked(*problems, scope=SCOPE, content=b"targets: []\n", warnings=()):
    """What `scope.yaml` says. Without `scope`, the problems are mistakes."""
    report = Report("scope.yaml")
    for field, text in problems:
        report.problem(field, text)
    for field, text in warnings:
        report.warn(field, text)
    return Checked(content, scope, report)


def built(tag, built_at):
    return Image(
        "hdock:" + tag, "sha256:1", ("light",), "", datetime.fromisoformat(built_at), 684_000_000
    )


class FakeCore:
    """What `core` returns. `error` is what it raises instead, if there is one."""

    def __init__(self):
        self.statuses = [engagement("lab-demo", State.RUNNING), engagement("lab-web")]
        self.images = [built("new", "2026-12-24T09:48:00+01:00")]
        self.foreign = []
        self.leftovers = []
        self.error = None
        self.reads = 0
        self.measured = []
        # Actions received, and what they raise or return.
        self.calls = []
        self.action_error = None
        self.result = ActionResult(changed=True)
        # What `check_deletable` raises, and what the zip lacks.
        self.check_error = None
        self.skipped = ()
        self.renamed = ()
        # Function that runs in place of the shell.
        self.shell = lambda: True
        # What it warns about once the shell is closed.
        self.shell_warning = None
        # What starting the container gave before the shell.
        self.ready = ActionResult(changed=False)
        # Folders of every engagement, the reads of them and function that runs before each one.
        # As in the real one, those that are missing here only appear when they are asked for.
        self.folders = {ROOT: Folder()}
        self.unread = {}
        self.listed = []
        self.disk = lambda: None
        # Directories opened in the file manager, and function that runs in its place.
        self.opened = []
        self.file_manager = lambda: None
        # What prevents starting, whether it is a mistake, and the engagements that were checked.
        self.problems = ()
        self.has_mistakes = False
        self.validated = []
        # Changes when their files do, as in the real one.
        self.stamps = 0
        # What the scope says, and its change if it is not recorded.
        self.scope = checked()
        self.scope_change = None
        # What the editor leaves each time, and function that runs in its place.
        self.edited = []
        self.editor = lambda: None
        # The private copies of the scope that are still open.
        self.drafts = 0
        # What cannot be read in the details, what saving them raises, and what it returns.
        self.details_error = None
        self.save_error = None
        self.saved = Saved(changed=True)

    def list_engagements(self):
        self.reads += 1
        if self.error is not None:
            raise self.error
        return list(self.statuses)

    def start(self, engagement_id):
        return self._act("start", engagement_id, State.RUNNING)

    def stop(self, engagement_id):
        return self._act("stop", engagement_id, State.STOPPED)

    def create(self, engagement_id, image, description, audit):
        kind = Kind.LAB
        if audit is not None:
            kind = Kind.AUDIT
        self.calls.append(("create", engagement_id, str(kind), image.tag, description))
        if self.action_error is not None:
            raise self.action_error
        self.statuses.append(engagement(engagement_id, description=description, kind=kind))
        self.statuses.sort(key=lambda status: status.id)

    def archive(self, engagement_id):
        self._act("archive", engagement_id, None)
        return Archive(
            Path("/zips") / (engagement_id + ".zip"), "9f" * 32, self.skipped, self.renamed
        )

    def check_deletable(self, engagement_id):
        if self.check_error is not None:
            raise self.check_error
        for status in self.statuses:
            if status.id == engagement_id:
                return Workspace(
                    engagement_id,
                    Path("/w"),
                    status.state,
                    timedelta(days=3),
                    timedelta(hours=1),
                    23,
                    4_100_000,
                )
        return None

    def delete(self, engagement_id):
        self._act("delete", engagement_id, None)
        self.statuses = [status for status in self.statuses if status.id != engagement_id]

    def remove_container(self, engagement_id):
        return self._act("remove_container", engagement_id, State.NO_CONTAINER)

    def open_shell(self, engagement_id, terminal, color_support, on_ready):
        on_ready(self.ready)
        self.calls.append(("shell", engagement_id, terminal, color_support))
        running = self.shell()
        self._change(engagement_id, State.RUNNING)
        return ShellResult(running, self.shell_warning)

    def read_tree(self, engagement_id):
        self.listed.append((engagement_id, None))
        self.disk()
        return dict(self.folders)

    def read_folders(self, engagement_id, folders):
        self.listed.append((engagement_id, [str(path) for path in folders]))
        self.disk()
        known = self.folders | self.unread
        return {path: known.get(path, Folder(problem="No such file")) for path in folders}

    def folder_path(self, engagement_id, folder):
        return Path("/w") / engagement_id / folder

    def open_folder(self, folder):
        self.opened.append(str(folder))
        self.file_manager()

    def validate(self, engagement_id):
        self.validated.append(engagement_id)
        return Validation(
            Path("/w") / engagement_id, None, None, None, self.problems, (), self.has_mistakes
        )

    def scope_status(self, engagement_id):
        if self.error is not None:
            raise self.error
        file = Path("/w") / engagement_id / "scope.yaml"
        return ScopeStatus(file, False, self.scope, self.scope_change)

    def record_scope(self, engagement_id, reason, expected=None):
        self.calls.append(("record", engagement_id, reason, expected))
        if self.save_error is not None:
            raise self.save_error
        return self.scope_status(engagement_id)

    @contextmanager
    def open_draft(self, engagement_id):
        self.drafts += 1
        try:
            yield FakeDraft(self, engagement_id)
        finally:
            self.drafts -= 1

    def read_details(self, engagement_id):
        if self.details_error is not None:
            raise self.details_error
        for status in self.statuses:
            if status.id == engagement_id:
                data = status.engagement
                report = Report("engagement.yaml")
                loaded = Loaded(b"", data, data, data.kind, report, has_mistakes=False)
                return Current(Path("/w") / engagement_id, loaded)
        raise AssertionError(engagement_id)

    def save_details(self, current, form):
        self.calls.append(("save", current.workspace.name, form))
        if self.save_error is not None:
            raise self.save_error
        return self.saved

    def _act(self, name, engagement_id, state):
        self.calls.append((name, engagement_id))
        if self.action_error is not None:
            raise self.action_error
        if state is not None:
            self._change(engagement_id, state)
        return self.result

    def _change(self, engagement_id, state):
        for position, status in enumerate(self.statuses):
            if status.id == engagement_id:
                self.statuses[position] = replace(status, state=state)

    def describe(self, status):
        self.measured.append(status.id)
        idle = timedelta(hours=20)
        return Workspace(status.id, Path("/w"), status.state, None, idle, 11, 1_200_000)


class FakeDraft:
    """In place of the private copy of the scope: the editor leaves each time what the test says."""

    def __init__(self, core, engagement_id):
        self._core = core
        self._id = engagement_id
        self._left = core.scope

    def edit(self):
        self._core.calls.append(("edit", self._id))
        self._core.editor()
        if self._core.edited:
            self._left = self._core.edited.pop(0)

    def check(self):
        return self._left

    def change(self, content):
        return self._core.scope_change

    def is_modified(self, content):
        return content != self._core.scope.content

    def save(self, content, change, reason):
        self._core.calls.append(("save scope", self._id, content, reason))
        if self._core.save_error is not None:
            raise self._core.save_error
        self._core.scope = self._left
        self._core.scope_change = None


class FakeBuilder:
    """In place of `images.build`: it goes on as the test says, and stops as `core` does."""

    def __init__(self, core):
        self._core = core
        self._orders = queue.Queue()
        self.modes = []
        # Whether the callback stopped it.
        self.stopped = False

    def step(self, name):
        self._orders.put(("step", name))

    def line(self, text):
        self._orders.put(("line", text))

    def end(self, error=None):
        self._orders.put(("end", error))

    def build(self, modes, on_line, base_digest=None, use_cache=False, on_step=None):
        assert not use_cache
        self.modes.append(modes)
        while True:
            order, value = self._orders.get(timeout=20)
            if order == "end":
                if value is not None:
                    raise value
                image = built("light-2026.12.24", "2026-12-24T16:40:00+01:00")
                self._core.images = [image, *self._core.images]
                return image
            try:
                {"step": on_step, "line": on_line}[order](value)
            except Exception:
                self.stopped = True
                raise
