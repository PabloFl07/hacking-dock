"""A simulated `core` for the TUI, and the data it returns."""

import queue
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from hdock.core.engagements import ActionResult, ShellResult
from hdock.core.files import ROOT, Folder
from hdock.core.images import Image
from hdock.core.inventory import EngagementStatus, State
from hdock.core.metadata import Engagement
from hdock.core.workspaces import Archive, Workspace

NOW = datetime.fromisoformat("2026-12-24T16:45:00+01:00")


def engagement(engagement_id, state=State.STOPPED, description="Web practice", warning=None):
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
    )
    return EngagementStatus(engagement_id, state, ("light",), data, created_at, warning)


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

    def list_engagements(self):
        self.reads += 1
        if self.error is not None:
            raise self.error
        return list(self.statuses)

    def start(self, engagement_id):
        return self._act("start", engagement_id, State.RUNNING)

    def stop(self, engagement_id):
        return self._act("stop", engagement_id, State.STOPPED)

    def create(self, engagement_id, image, description):
        self.calls.append(("create", engagement_id, image.tag, description))
        if self.action_error is not None:
            raise self.action_error
        self.statuses.append(engagement(engagement_id, description=description))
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
