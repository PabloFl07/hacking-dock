import stat

import pytest

from hdock.core import paths
from hdock.core.errors import HdockError, UsageError


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """Temporary home directory: no test touches the user's."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    return tmp_path


def write_config(content):
    file = paths.config_file()
    file.parent.mkdir(parents=True)
    file.write_text(content, encoding="utf-8")
    return file


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


@pytest.mark.parametrize(
    "engagement_id", ["../x", "A", "a b", "-x", "", "ab", "a" * 41, "abc\n", "abc-", "añb"]
)
def test_invalid_id_never_becomes_a_path(engagement_id):
    """An invalid id is rejected and no path is obtained.

    Case: with "../x", a directory outside the workspaces is created or read.
    Affects: core.paths.workspace_dir
    How: ids with characters, lengths or hyphens that are not allowed.
    """
    with pytest.raises(UsageError) as caught:
        paths.workspace_dir(engagement_id)
    assert caught.value.exit_code == 2


@pytest.mark.parametrize("engagement_id", ["abc", "a" * 40, "lab-demo-2"])
def test_valid_id_gives_its_workspace(home, engagement_id):
    """A valid id gives a directory with its name.

    Case: validation rejects the shortest or longest ids by one character.
    Affects: core.paths.workspace_dir
    How: ids of 3 and 40 characters and one with hyphens.
    """
    expected = home / ".local/share/hdock/workspaces" / engagement_id
    assert paths.workspace_dir(engagement_id) == expected


@pytest.mark.parametrize("value", [None, "", "relative"])
def test_default_paths_without_valid_xdg(home, monkeypatch, value):
    """Without valid XDG variables, the default paths are used.

    Case: with an empty XDG_DATA_HOME, the workspaces end up in the current directory.
    Affects: core.paths.load_settings, core.paths.config_file
    How: variables unset, empty and with a relative path.
    """
    if value is not None:
        monkeypatch.setenv("XDG_CONFIG_HOME", value)
        monkeypatch.setenv("XDG_DATA_HOME", value)
    data = home / ".local/share/hdock"
    assert paths.load_settings() == paths.Settings(data / "workspaces", data / "shared")
    assert paths.config_file() == home / ".config/hdock/config.toml"


def test_xdg_variables_are_respected(home, monkeypatch):
    """The XDG variables change where data and configuration are stored.

    Case: XDG_DATA_HOME is ignored and the data goes to a disk the user did not want.
    Affects: core.paths.load_settings, core.paths.config_file
    How: both variables with different absolute paths.
    """
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "c"))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / "d"))
    assert paths.load_settings().shared_dir == home / "d/hdock/shared"
    assert paths.config_file() == home / "c/hdock/config.toml"


def test_config_accepts_absolute_and_home_paths(home):
    """The paths in config.toml can be absolute or start with ~.

    Case: "~" is not expanded and a directory with that name is created.
    Affects: core.paths.load_settings
    How: config.toml with a path of each kind.
    """
    write_config('workspaces_dir = "/srv/ws"\nshared_dir = "~/common"\n')
    settings = paths.load_settings()
    assert str(settings.workspaces_dir) == "/srv/ws"
    assert settings.shared_dir == home / "common"


@pytest.mark.parametrize(
    ("content", "mentioned"),
    [
        ('shared_dir = "relative"', "shared_dir"),
        ('shared_dir = ""', "shared_dir"),
        ("shared_dir = 3", "shared_dir"),
        ('shared_dirr = "/srv"', "shared_dirr"),
        ("shared_dir = ", "TOML"),
        ("operator = 3", "operator"),
        ('operator = " "', "operator"),
        ("file_manager = 3", "file_manager"),
        ('file_manager = " "', "file_manager"),
        ("file_manager = \"''\"", "file_manager"),
        ('file_manager = "nautilus \'x"', "file_manager"),
    ],
)
def test_wrong_config_is_rejected(content, mentioned):
    """An incorrect config.toml gives an error that says which file and which key.

    Case: a typo is silently ignored and the default paths are used.
    Affects: core.paths.load_settings
    How: relative path, empty path, number, unknown key, malformed TOML, and a program that
        is empty or has an unclosed quote.
    """
    file = write_config(content)
    with pytest.raises(HdockError) as caught:
        paths.load_settings()
    assert str(file) in str(caught.value)
    assert mentioned in str(caught.value)


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ("", ("xdg-open",)),
        ('file_manager = "nautilus"', ("nautilus",)),
        ('file_manager = "kitty yazi"', ("kitty", "yazi")),
        ("file_manager = \"'/opt/my files/run' --new\"", ("/opt/my files/run", "--new")),
    ],
)
def test_file_manager_can_have_options(config, expected):
    """The file manager is a program with its options, or the one of the desktop.

    Case: "kitty yazi" is looked for as a program with a space in its name.
    Affects: core.paths.load_settings
    How: no key, a program alone, one with an argument and one with a space in its path.
    """
    write_config(config)
    assert paths.load_settings().file_manager == expected


@pytest.mark.parametrize(
    ("config", "expected"), [('operator = " A. Person "', "A. Person"), ("", "system-user")]
)
def test_operator_is_the_configured_one_or_the_system_user(monkeypatch, config, expected):
    """The logs carry the name in config.toml and, without it, the user's.

    Case: without configuration, nobody signs the changes of the scope.
    Affects: core.paths.operator
    How: config.toml with a name between spaces, and empty.
    """
    monkeypatch.setenv("LOGNAME", "system-user")
    write_config(config)
    assert paths.operator() == expected


@pytest.mark.parametrize("value", [None, "", "relative", "/missing", "{home}/file"])
def test_missing_runtime_dir_is_explained(home, monkeypatch, value):
    """Without the private directory in memory, the error names the variable.

    Case: the scope of a client ends up in the current directory or on the disk.
    Affects: core.paths.runtime_dir
    How: the variable unset, empty, relative, and pointing to nothing and to a file.
    """
    (home / "file").touch()
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    if value is not None:
        monkeypatch.setenv("XDG_RUNTIME_DIR", value.format(home=home))
    with pytest.raises(HdockError, match="XDG_RUNTIME_DIR"):
        paths.runtime_dir()


def test_base_dirs_are_private_and_existing_ones_are_kept(home):
    """New directories are the user's only, and existing ones are not touched.

    Case: other users of the machine can read the newly created workspaces.
    Affects: core.paths.ensure_base_dirs
    How: shared/ already exists with 0755; the directories are created twice.
    """
    data = home / ".local/share/hdock"
    (data / "shared").mkdir(parents=True)
    (data / "shared").chmod(0o755)
    paths.ensure_base_dirs()
    paths.ensure_base_dirs()
    assert mode(data / "workspaces") == 0o700
    assert mode(data / "shared") == 0o755


def test_base_dir_that_cannot_be_created_is_reported(home):
    """If a directory cannot be created, the error says which one.

    Case: there is a file with that name and the user sees a Python traceback.
    Affects: core.paths.ensure_base_dirs
    How: shared_dir points to a regular file.
    """
    (home / "occupied").touch()
    write_config('shared_dir = "~/occupied"')
    with pytest.raises(HdockError, match="occupied"):
        paths.ensure_base_dirs()
