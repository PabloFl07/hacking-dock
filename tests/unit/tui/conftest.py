"""The fixtures of the TUI tests."""

from contextlib import contextmanager

import pytest
from fake_core import NOW, FakeBuilder, FakeCore

from hdock.core import (
    clock,
    creation,
    engagements,
    files,
    host,
    images,
    inventory,
    metadata_changes,
    metadata_form,
    readiness,
    scope_draft,
    workspaces,
)
from hdock.tui import build as build_module
from hdock.tui import main_screen
from hdock.tui.app import HdockApp


@contextmanager
def _suspended():
    try:
        yield
    except BaseException as error:
        # The real one would not take the terminal back.
        pytest.fail("The TUI is left suspended: {!r}".format(error))


@pytest.fixture
def core(monkeypatch):
    fake = FakeCore()
    monkeypatch.setattr(inventory, "list_all", fake.list_engagements)
    monkeypatch.setattr(inventory, "foreign_dirs", lambda: list(fake.foreign))
    monkeypatch.setattr(workspaces, "leftovers", lambda: list(fake.leftovers))
    monkeypatch.setattr(images, "list_all", lambda: list(fake.images))
    monkeypatch.setattr(workspaces, "describe", lambda status: fake.describe(status))
    monkeypatch.setattr(creation, "create", fake.create)
    monkeypatch.setattr(files, "read_tree", fake.read_tree)
    monkeypatch.setattr(files, "read", fake.read_folders)
    monkeypatch.setattr(files, "folder_path", fake.folder_path)
    monkeypatch.setattr(host, "open_folder", fake.open_folder)
    for name in ("start", "stop", "open_shell", "remove_container"):
        monkeypatch.setattr(engagements, name, getattr(fake, name))
    for name in ("archive", "check_deletable", "delete"):
        monkeypatch.setattr(workspaces, name, getattr(fake, name))
    for name in ("validate", "scope_status", "record_scope"):
        monkeypatch.setattr(readiness, name, getattr(fake, name))
    monkeypatch.setattr(readiness, "stamp", lambda workspace: (fake.stamps,))
    monkeypatch.setattr(scope_draft, "open_draft", fake.open_draft)
    monkeypatch.setattr(metadata_changes, "read", fake.read_details)
    monkeypatch.setattr(metadata_form, "save", fake.save_details)
    # Without a terminal, Textual cannot lend it.
    monkeypatch.setattr(HdockApp, "suspend", lambda self: _suspended())
    monkeypatch.setattr(clock, "now", lambda: NOW)
    # The tests refresh by hand.
    monkeypatch.setattr(main_screen, "REFRESH_SECONDS", 3600)
    return fake


@pytest.fixture
def builder(core, monkeypatch):
    fake = FakeBuilder(core)
    monkeypatch.setattr(images, "build", fake.build)
    monkeypatch.setattr(build_module, "REFRESH_SECONDS", 0.05)
    yield fake
    # So that no thread is left waiting.
    fake.end()
