import shutil

import pytest


def test_path_is_the_only_output(cli, podman, lab):
    """`path` shows the directory of an engagement and nothing else, without asking Podman.

    Case: `cd "$(hdock path lab-one)"` fails because of a header or a warning in the output.
    Affects: cli.path, core.inventory.workspace_path
    How: a new engagement; the commands that Podman receives are counted.
    """
    before = len(podman.calls)
    result = cli("path", "lab-one")
    assert (result.code, result.out, result.err) == (0, "{}\n".format(lab), "")
    assert len(podman.calls) == before


@pytest.mark.parametrize(
    ("situation", "engagement_id", "code", "reason"),
    [
        ("another name", "lab-two", 1, "missing"),
        ("only the container", "lab-one", 1, "missing"),
        ("foreign", "lab-one", 1, "is not an hdock workspace"),
        ("not an id", "../lab-one", 2, "Invalid identifier"),
    ],
)
def test_path_that_cannot_be_used_is_not_shown(cli, lab, situation, engagement_id, code, reason):
    """Without a directory of hdock's, `path` fails and its output is empty.

    Case: a script goes on in a directory that does not exist, or that belongs to someone else.
    Affects: cli.path, core.inventory.workspace_path
    How: an engagement that does not exist, one without its directory, one without its marker
        and a path in place of the ID.
    """
    if situation == "only the container":
        shutil.rmtree(lab)
    elif situation == "foreign":
        (lab / ".hdock").unlink()
    result = cli("path", engagement_id)
    assert (result.code, result.out) == (code, "")
    assert reason in result.err
