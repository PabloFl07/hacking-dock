"""The TUI on top of the real `core`."""

import asyncio

from hdock.tui.app import HdockApp


def test_tui_shows_what_the_cli_created(cli, podman, lab):
    """The TUI shows the engagements and images there are, and changes nothing.

    Case: it reads a field that `core` does not fill in like that, or starts something on opening.
    Affects: tui.main_screen, core.engagements, core.images, core.workspaces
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
