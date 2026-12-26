import shutil

import pytest
import yaml

from hdock.core import paths
from hdock.core.process import Result


def damage(workspace):
    (workspace / "engagement.yaml").write_text("id: [", encoding="utf-8")


def prepare(situation, podman, workspace):
    """Puts `lab-one` in a situation. `stop` and `rm` start from a running container."""
    if situation == "stopped":
        return
    podman.container("lab-one")["State"] = "running"
    if situation == "no container":
        podman.containers.clear()
    elif situation == "no workspace":
        shutil.rmtree(workspace)
    elif situation == "damaged":
        damage(workspace)
    elif situation == "nothing":
        podman.containers.clear()
        shutil.rmtree(workspace)


@pytest.mark.parametrize(
    ("situation", "command", "code", "effect"),
    [
        ("running", "start", 0, None),
        ("stopped", "stop", 0, None),
        ("stopped", "start", 0, "running"),
        ("running", "stop", 0, "exited"),
        ("running", "rm", 0, "deleted"),
        ("no container", "start", 1, None),
        ("no container", "stop", 1, None),
        ("no container", "rm", 0, None),
        ("no workspace", "start", 1, None),
        ("no workspace", "stop", 0, "exited"),
        ("no workspace", "rm", 0, "deleted"),
        ("damaged", "start", 1, None),
        ("damaged", "stop", 0, "exited"),
        ("damaged", "rm", 0, "deleted"),
        ("nothing", "start", 1, None),
        ("nothing", "stop", 1, None),
        ("nothing", "rm", 1, None),
    ],
)
def test_command_in_each_situation(
    cli, podman, lab, journal_of, snapshot, situation, command, code, effect
):
    """Each command does what is expected in each state, and only actual changes are logged.

    Case: a damaged engagement cannot be stopped, one without a workspace is started, or
        repeating a command fails or clutters the log.
    Affects: core.engagements.start, core.engagements.stop, core.engagements.remove_container
    How: the cells of the table in h3-auditorias.md; the container, the log and the other
        files of the workspace are checked.
    """
    prepare(situation, podman, lab)
    before = podman.container("lab-one")
    if before is not None:
        before = before["State"]
    files = snapshot(lab)
    args = [command, "lab-one"]
    if command == "rm":
        args.append("--yes")

    result = cli(*args)

    assert result.code == code
    after = podman.container("lab-one")
    if effect == "deleted":
        assert after is None
    elif effect is None:
        assert after is None or after["State"] == before
    else:
        assert after["State"] == effect
    if lab.exists():
        actions = [entry["action"] for entry in journal_of(lab)]
        assert actions == ["create", "scope"] + [command] * (effect is not None)
        # Nothing else ever changes, not even with rm.
        files.pop("logs/management.log")
        current = snapshot(lab)
        current.pop("logs/management.log")
        assert current == files
    elif effect is not None:
        assert "is not logged" in result.err


def test_podman_failure_is_recorded(cli, podman, lab, journal_of):
    """An action that fails is logged with its reason.

    Case: the log says the engagement was stopped when it was still running.
    Affects: core.engagements.stop
    How: the fake Podman fails on stop with the container running.
    """
    cli("start", "lab-one")
    podman.failures["stop"] = Result(125, "", "Error: reason from Podman")
    result = cli("stop", "lab-one")
    last = journal_of(lab)[-1]
    assert result.code == 1
    assert "reason from Podman" in result.err
    assert (last["action"], last["result"]) == ("stop", "error")
    assert "reason from Podman" in last["detail"]["error"]


def test_container_with_another_workspace_is_not_started(cli, podman, lab, isolated_home):
    """A container that writes to another directory is not started.

    Case: after changing workspaces_dir, work is done on a copy and the data goes to the other.
    Affects: core.engagements.start
    How: the workspace is copied to another directory and config.toml points to it.
    """
    shutil.copytree(lab, isolated_home / "other/lab-one")
    config = paths.config_file()
    config.parent.mkdir(parents=True)
    config.write_text('workspaces_dir = "~/other"\n', encoding="utf-8")
    result = cli("start", "lab-one")
    assert result.code == 1
    assert str(lab) in result.err
    assert str(isolated_home / "other/lab-one") in result.err
    assert podman.container("lab-one")["State"] == "created"


@pytest.mark.parametrize("args", [["start"], ["stop"], ["rm", "--yes"]])
def test_foreign_container_is_not_touched(cli, podman, args):
    """A container with an hdock name but created by something else is left alone.

    Case: `rm` deletes a user's container that only matches by name.
    Affects: core.engagements
    How: container `hdock-lab-x` running and without the engagement label.
    """
    podman.add_container("hdock-lab-x", {"io.hdock.managed": "true"}, "running")
    command, *options = args
    assert cli(command, "lab-x", *options).code == 1
    assert podman.container("lab-x")["State"] == "running"


@pytest.mark.parametrize(
    ("answers", "terminal", "code", "removed"),
    [
        ("y\n", True, 0, True),
        ("n\n", True, 1, False),
        ("\n", True, 1, False),
        ("", True, 1, False),
        ("y\n", False, 2, False),
    ],
)
def test_removal_needs_an_explicit_yes(cli, podman, lab, answers, terminal, code, removed):
    """`rm` only deletes if the user answers yes in a terminal.

    Case: an extra Enter, Ctrl+D or a script delete the container.
    Affects: cli.rm
    How: yes, no, Enter, end of input and a yes that arrives through a pipe.
    """
    assert cli("rm", "lab-one", answers=answers, terminal=terminal).code == code
    assert (podman.container("lab-one") is None) == removed


def test_list_shows_every_state_in_order(cli, podman, image, workspaces):
    """`ls` shows every engagement with its state, sorted by id.

    Case: an engagement without a container or a workspace drops off the list and is forgotten.
    Affects: core.engagements.list_all, cli.ls
    How: one engagement in each state, a half-made hidden directory and a container
        launched by hand from an hdock image.
    """
    for name in ("lab-d", "lab-c", "lab-b", "lab-a"):
        cli("create", name, "--modes", "light")
    cli("start", "lab-a")
    cli("rm", "lab-c", "--yes")
    shutil.rmtree(workspaces / "lab-d")
    (workspaces / ".create-abc").mkdir()
    podman.add_container("by-hand", {"io.hdock.managed": "true"}, "running")

    result = cli("ls")

    assert result.code == 0
    rows = [line.split("  ") for line in result.out.splitlines()[1:]]
    found = [(row[0], [cell for cell in row[1:] if cell][0].strip()) for row in rows]
    assert found == [
        ("lab-a", "running"),
        ("lab-b", "stopped"),
        ("lab-c", "no container"),
        ("lab-d", "no workspace"),
    ]
    assert "lab-d" in result.err


def test_list_asks_podman_once(cli, podman, image):
    """`ls` makes a single call to Podman, however many engagements there are.

    Case: one query per engagement makes `ls` take seconds.
    Affects: core.engagements.list_all
    How: three engagements; the commands `ls` issues are counted.
    """
    for name in ("lab-a", "lab-b", "lab-c"):
        cli("create", name, "--modes", "light")
    podman.calls.clear()
    assert len(cli("ls").out.splitlines()) == 4
    assert podman.commands() == ["ps"]


def change(**changes):
    def apply(content):
        content.update(changes)
        return yaml.safe_dump(content)

    return apply


def without(key):
    def apply(content):
        del content[key]
        return yaml.safe_dump(content)

    return apply


@pytest.mark.parametrize(
    "damaged",
    [
        lambda content: "id: [",
        lambda content: "",
        without("image"),
        change(schema_version=1),
        change(schema_version=3),
        change(schema_version=True),
        change(type="real"),
        change(id="lab-other"),
        change(description=7),
        change(dates={"created": "2026-12-22T13:40:00"}),
        change(dates={"created": "yesterday"}),
    ],
)
def test_damaged_engagement_does_not_hide_the_others(cli, lab, workspaces, damaged):
    """With a damaged engagement.yaml, `ls` warns and shows the others (R20).

    Case: a badly hand-edited file stops the user from seeing any engagement.
    Affects: core.engagements.list_all
    How: broken or empty YAML, missing field, another version, and invalid type, id, text
        and dates, next to a healthy engagement.
    """
    cli("create", "lab-bad", "--modes", "light")
    file = workspaces / "lab-bad/engagement.yaml"
    content = yaml.safe_load(file.read_text(encoding="utf-8"))
    file.write_text(damaged(content), encoding="utf-8")
    result = cli("ls")
    assert result.code == 0
    assert "lab-one" in result.out
    assert "hdock:light-2026.12.22" in result.out
    assert "lab-bad" in result.out
    assert str(file) in result.err


def test_extra_keys_in_engagement_are_accepted(cli, lab):
    """A key added by hand to engagement.yaml does not break it.

    Case: a note from the user, or a field from a later version, prevents starting.
    Affects: core.engagements.start
    How: a key is added at the end of the file.
    """
    with (lab / "engagement.yaml").open("a", encoding="utf-8") as file:
        file.write("note: review\n")
    assert cli("start", "lab-one").code == 0
