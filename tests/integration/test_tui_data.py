"""The TUI on top of the real `core`."""

import asyncio
import zipfile

from hdock.core import inventory, paths
from hdock.core.process import Result
from hdock.tui.app import HdockApp


def test_tui_shows_what_the_cli_created(cli, podman, lab):
    """The TUI shows the engagements and images there are, and changes nothing.

    Case: it reads a field that `core` does not fill in like that, or starts something on opening.
    Affects: tui.main_screen, core.inventory, core.images, core.workspaces
    How: a newly created engagement, next to a directory that is not hdock's.
    """
    (lab.parent / "backup").mkdir()
    podman.calls.clear()

    async def read():
        app = HdockApp()
        async with app.run_test(size=(120, 34), notifications=True) as pilot:
            for _ in range(2):
                await app.workers.wait_for_complete()
                await pilot.pause()
            strips = app.screen._compositor.render_strips()
            return "\n".join("".join(segment.text for segment in strip) for strip in strips)

    text = asyncio.run(read())
    files = len([path for path in lab.rglob("*") if path.is_file()])
    for expected in (
        "lab-one",
        "stopped",
        "hdock:light-2026.12.22",
        "404 MB",
        "~/.local/share/hdock/workspaces/lab-one",
        "{}, ".format(files),
        "backup is not an hdock workspace",
    ):
        assert expected in text
    assert set(podman.commands()) == {"ps", "images"}


def test_engagement_created_from_the_tui(cli, podman, lab, workspaces):
    """An engagement created in the TUI is the same as one created with the CLI.

    Case: the TUI passes the image or the description wrong, or hides why it failed.
    Affects: tui.main_screen, tui.new_dialogs, core.creation.create
    How: an ID that already exists, whose error comes from `core`, and then a free one.
    """

    async def run():
        app = HdockApp()
        async with app.run_test(size=(120, 34)) as pilot:

            async def settle():
                for _ in range(2):
                    while app._main._actions.untold:
                        await pilot.pause(0.01)
                    await app.workers.wait_for_complete()
                    await pilot.pause()

            await settle()
            await pilot.press("n", *"lab-one", "tab", *"SMB", "enter")
            await settle()
            strips = app.screen._compositor.render_strips()
            text = "\n".join("".join(segment.text for segment in strip) for strip in strips)
            assert "already exists. Use another identifier" in text
            await pilot.press("2", "enter")
            await settle()
            return app._main.query_one("#engagements").selected

    assert asyncio.run(run()) == "lab-one2"
    created = inventory.get_status("lab-one2").engagement
    assert created.description == "SMB"
    assert created.image_tag == "hdock:light-2026.12.22"
    assert podman.container("lab-one2")["State"] == "created"


def test_archive_and_delete_from_the_tui(cli, podman, lab, workspaces, tmp_path, monkeypatch):
    """What is archived in the TUI is a real zip, and what is deleted is gone.

    Case: the TUI says that it was deleted, and the container or the files are still there.
    Affects: tui.main_screen, tui.delete_dialogs, core.workspaces
    How: `d`, "Archive first" and the name, on an engagement with a container.
    """
    downloads = tmp_path / "zips"
    downloads.mkdir()
    monkeypatch.setattr(paths, "archive_dir", lambda: downloads)
    (lab / "notes" / "finding.md").write_text("192.0.2.10", encoding="utf-8")

    async def run():
        app = HdockApp()
        async with app.run_test(size=(120, 34)) as pilot:

            async def settle():
                for _ in range(2):
                    while app._main._actions.untold:
                        await pilot.pause(0.01)
                    await app.workers.wait_for_complete()
                    await pilot.pause()

            await settle()
            await pilot.press("d")
            await settle()
            await pilot.click("#archive")
            await settle()
            assert lab.is_dir()
            await pilot.click("#yes")
            await settle()
            await pilot.press(*"lab-one", "enter")
            await settle()
            return app._main.query_one("#engagements").selected

    assert asyncio.run(run()) is None
    assert not lab.exists()
    assert podman.container("lab-one") is None
    [file] = downloads.iterdir()
    with zipfile.ZipFile(file) as saved:
        assert saved.read("lab-one/notes/finding.md") == b"192.0.2.10"


def test_folder_opens_from_the_tui(podman, lab):
    """`o` gives the real directory of the engagement to the file manager of the configuration.

    Case: the TUI ignores the configuration, or opens the directory of the workspaces.
    Affects: tui.flows.Flows.open_folder, core.host.open_folder, core.paths.load_settings
    How: a file manager with an option, replaced; then its directory loses the marker.
    """
    file = paths.config_file()
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text('file_manager = "explorer --new"\n', encoding="utf-8")
    podman.programs["explorer"] = lambda args: Result(0, "", "")

    async def run():
        app = HdockApp()
        async with app.run_test(size=(120, 34)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            await pilot.press("o")
            async with asyncio.timeout(10):
                while not podman.other_calls:
                    await pilot.pause(0.01)
            (lab / ".hdock").unlink()
            async with asyncio.timeout(10):
                while app.screen is app._main:
                    await pilot.press("o")
                    await pilot.pause(0.01)
            return app.screen._texts[1]

    assert "is not an hdock workspace" in asyncio.run(run())
    assert podman.other_calls[0] == ["explorer", "--new", str(lab)]


def test_tree_shows_the_real_files(podman, lab):
    """`t` shows what there is in the directory of the engagement, and `o` opens it.

    Case: the tree asks `core` for a folder with a path that it does not understand.
    Affects: tui.files_screen, core.files, core.host.open_folder
    How: a new engagement with too many files to read them all, and a link; the folder with
        them is unfolded and opened.
    """
    (lab / "evidence").mkdir(exist_ok=True)
    for number in range(300):
        (lab / "evidence/{:03}".format(number)).touch()
    (lab / "a-link").symlink_to("/etc")
    podman.programs["xdg-open"] = lambda args: Result(0, "", "")
    names = sorted((path.name for path in lab.iterdir()), key=str.casefold)
    down = ["j"] * (names.index("evidence") + 1)

    async def run():
        app = HdockApp()
        async with app.run_test(size=(120, 34)) as pilot:
            for keys in (["t"], [*down, "enter"], ["o"]):
                await app.workers.wait_for_complete()
                await pilot.pause()
                await pilot.press(*keys)
            await app.workers.wait_for_complete()
            async with asyncio.timeout(10):
                while not podman.other_calls:
                    await pilot.pause(0.01)
            strips = app.screen._compositor.render_strips()
            return "\n".join("".join(segment.text for segment in strip) for strip in strips)

    shown = asyncio.run(run())
    assert "├── a-link → /etc" in shown
    assert "├── ▼ evidence" in shown
    assert "│   ├── 000  0 B, less than 1 hour ago" in shown
    assert podman.other_calls == [["xdg-open", str(lab / "evidence")]]
