"""The two files of an engagement, from the commands and through `validate`."""

import pytest
import yaml

from hdock.core import engagements


def edit(workspace, **changes):
    file = workspace / "engagement.yaml"
    content = yaml.safe_load(file.read_text(encoding="utf-8"))
    content.update(changes)
    file.write_text(yaml.safe_dump(content), encoding="utf-8")


def test_new_lab_is_valid(cli, lab):
    """What `create` writes passes hdock's own validation, and the lab starts.

    Case: the template of the scope has a mistake, and every new engagement is born broken.
    Affects: core.engagements.create, core.engagements.validate, resources/workspace
    How: a lab just created; its scope is empty, which is only a warning.
    """
    found = engagements.validate("lab-one")
    assert found.problems == ()
    assert [(item.file, item.field) for item in found.warnings] == [("scope.yaml", "targets")]
    assert found.engagement.kind == "lab"
    assert found.scope.targets == ()
    assert cli("start", "lab-one").code == 0


def test_examples_of_the_template_are_valid(lab):
    """The commented examples of `scope.yaml` work when they are used.

    Case: the user follows the example and hdock rejects it.
    Affects: resources/workspace/scope.yaml
    How: the comments of the targets are uncommented and the window is filled as it says.
    """
    file = lab / "scope.yaml"
    text = file.read_text(encoding="utf-8")
    text = text.replace("targets: []\n", "").replace("# One entry for each", "targets: #")
    text = text.replace("#   - ", "  - ").replace("#     ", "    ")
    text = text.replace("restrictions: []\n", "").replace("  - No denial", "# - No denial")
    text = text.replace("days: []      # ", "days: ").replace("hours:        # ", "hours: ")
    text = text.replace("09:00-14:00. If", "09:00-14:00 # If")
    text = text.replace("timezone:     # ", "timezone: ")
    file.write_text(text, encoding="utf-8")
    edit(lab, type="audit")
    found = engagements.validate("lab-one")
    assert [str(item) for item in found.problems if item.file == "scope.yaml"] == []
    assert len(found.scope.targets) == 2
    assert found.scope.window.days == engagements.scope.DAYS


def test_problems_of_both_files_come_together(lab):
    """A single check tells what is wrong in both files.

    Case: the scope is only looked at once the other file is right.
    Affects: core.engagements.validate
    How: an audit without any of its data, with a typo in the scope.
    """
    edit(lab, type="audit")
    with (lab / "scope.yaml").open("a", encoding="utf-8") as file:
        file.write("exluded: []\n")
    found = engagements.validate("lab-one")
    places = {(item.file, item.field) for item in found.problems}
    assert {
        ("engagement.yaml", "client"),
        ("engagement.yaml", "authorization.signer"),
        ("engagement.yaml", "dates.start"),
        ("scope.yaml", "exluded"),
        ("scope.yaml", "targets"),
        ("scope.yaml", "window.hours"),
    } <= places


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"schema_version": 1}, "schema_version must be 2"),
        ({"schema_version": 3}, "schema_version must be 2"),
        ({"type": "audit"}, "cannot start audits yet"),
    ],
)
def test_what_cannot_start_is_left_as_it_is(
    cli, podman, lab, isolated_home, snapshot, changes, reason
):
    """An audit, or a file of another version, does not start; the rest of the commands work.

    Case: an audit starts without anyone checking its authorization, or the data of an older
        engagement cannot be recovered.
    Affects: core.engagements.start, core.workspaces.archive
    How: start; then ls, archive and rm, with the file compared before and after.
    """
    edit(lab, **changes)
    before = snapshot(lab)
    result = cli("start", "lab-one")
    assert result.code == 1
    assert reason in result.err
    assert podman.container("lab-one")["State"] == "created"
    assert "lab-one" in cli("ls").out
    assert cli("archive", "lab-one", "--dest", str(isolated_home)).code == 0
    assert len(list(isolated_home.glob("*.zip"))) == 1
    assert snapshot(lab) == before
    assert cli("rm", "lab-one", "--yes").code == 0
    assert (lab / "engagement.yaml").is_file()
