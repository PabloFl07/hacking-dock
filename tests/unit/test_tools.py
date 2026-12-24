from pathlib import Path

import pytest

from hdock.core import tools
from hdock.core.errors import HdockError, UsageError

FIXTURES = Path(__file__).parent.parent / "fixtures"


@pytest.fixture
def tools_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "_tools_dir", lambda: tmp_path)
    write_mode(tmp_path, "base", "zsh", "jq")
    return tmp_path


def write_mode(directory, mode, *packages):
    content = 'description = "Test"\n'
    for package in packages:
        content += '[[tool]]\nname = "{}"\nsource = "apt"\n'.format(package)
    (directory / (mode + ".toml")).write_text(content, encoding="utf-8")


def test_light_mode_installs_the_reviewed_packages():
    """The light mode installs exactly the reviewed list.

    Case: editing a TOML makes jq disappear and the shell stops logging commands.
    Affects: core.tools.resolve_packages, resources/tools
    How: the real TOML files are compared with the package list stored in fixtures.
    """
    expected = (FIXTURES / "packages-light.txt").read_text(encoding="utf-8").split()
    assert tools.resolve_packages(["light"]) == expected


def test_modes_are_combined_without_order_or_repetitions(tools_dir):
    """The order and repetitions when asking for modes do not change the result.

    Case: `wifi,ad` and `ad,wifi` give different images and the one already built is not found.
    Affects: core.tools.normalize_modes, core.tools.resolve_packages
    How: two modes that share a package, requested out of order and with one repeated.
    """
    write_mode(tools_dir, "wifi", "nmap", "aircrack-ng")
    write_mode(tools_dir, "ad", "nmap", "bloodhound")
    asked = ["wifi", "ad", "wifi"]
    assert tools.normalize_modes(asked) == ["ad", "wifi"]
    assert tools.resolve_packages(asked) == ["aircrack-ng", "bloodhound", "jq", "nmap", "zsh"]


@pytest.mark.parametrize("modes", [[], [""], ["foo"], ["base"], ["../light"]])
def test_invalid_modes_show_the_available_ones(modes):
    """A mode that cannot be requested gives an error that shows the available ones.

    Case: `base` is accepted as a mode and an image without tools comes out.
    Affects: core.tools.normalize_modes, core.tools.available_modes
    How: none, empty, one that does not exist, `base` and a path.
    """
    with pytest.raises(UsageError, match="Available: light$"):
        tools.normalize_modes(modes)


@pytest.mark.parametrize(
    ("content", "mentioned"),
    [
        ('[[tool]]\nname = "impacket"\nsource = "pipx"\n', "impacket"),
        ('[[tool]]\nname = "nmap; id"\nsource = "apt"\n', "nmap; id"),
        ('[[tool]]\nname = "--allow-downgrades"\nsource = "apt"\n', "--allow-downgrades"),
        ('[[tool]]\nname = "nmap"\nsource = "apt"\nversion = "7"\n', "version"),
        ('[[tools]]\nname = "nmap"\nsource = "apt"\n', "tools"),
        ("", "tool"),
        ("[[tool]\n", "TOML"),
    ],
)
def test_wrong_tool_list_is_rejected(tools_dir, content, mentioned):
    """An incorrect tool list does not reach the build (R9).

    Case: a name in the TOML reaches apt as an option or a command, or a typo is ignored.
    Affects: core.tools.resolve_packages
    How: unsupported source, names that are not packages, unknown keys, empty list and
        malformed TOML; the error names the file and the problem.
    """
    text = 'description = "Test"\n' + content
    (tools_dir / "bad.toml").write_text(text, encoding="utf-8")
    with pytest.raises(HdockError) as error:
        tools.resolve_packages(["bad"])
    assert "bad.toml" in str(error.value)
    assert mentioned in str(error.value)
