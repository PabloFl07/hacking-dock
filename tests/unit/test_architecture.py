import ast
from pathlib import Path

import pytest

import hdock

PACKAGE = Path(hdock.__file__).parent
CORE = PACKAGE / "core"


def imported_names(source, package):
    """Full names of everything imported, relative imports included."""
    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            parts = []
            if node.level > 0:
                package_parts = package.split(".")
                parts = package_parts[: len(package_parts) - node.level + 1]
            if node.module is not None:
                parts.append(node.module)
            base = ".".join(parts)
            names.add(base)
            names.update(base + "." + alias.name for alias in node.names)
    return names


def imports_module(source, package, module):
    names = imported_names(source, package)
    return any(name == module or name.startswith(module + ".") for name in names)


def called_names(source):
    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            names.add(node.func.id)
    return names


def files_importing(directory, module):
    found = set()
    for file in directory.rglob("*.py"):
        package = ".".join(["hdock", *file.parent.relative_to(PACKAGE).parts])
        if imports_module(file.read_text(encoding="utf-8"), package, module):
            found.add(file.relative_to(PACKAGE).as_posix())
    return found


@pytest.mark.parametrize("module", ["typer", "textual"])
def test_core_does_not_import_interface_libraries(module):
    """`core` can be used without any interface (R29).

    Case: someone shows a Typer message from core and the TUI can no longer use it.
    Affects: core
    How: the imports of every file in core are walked with ast.
    """
    assert files_importing(CORE, module) == set()


def test_only_process_imports_subprocess():
    """External programs are run from a single module (R30).

    Case: a module calls subprocess on its own and the unit tests run podman.
    Affects: hdock
    How: the imports of the whole package are walked with ast.
    """
    assert files_importing(PACKAGE, "subprocess") == {"core/process.py"}


def test_only_podman_and_host_import_process():
    """Only `podman` and `host` can run programs.

    Case: engagements builds podman commands without going through podman.py.
    Affects: hdock
    How: the imports of the whole package are walked with ast.
    """
    allowed = {"core/podman.py", "core/host.py"}
    assert files_importing(PACKAGE, "hdock.core.process") <= allowed


@pytest.mark.parametrize(
    "module",
    ["hdock.core.podman", "hdock.core.containers", "hdock.core.markers", "hdock.core.journal"],
)
def test_interfaces_do_not_skip_the_logic(module):
    """`cli` and `tui` use the operations of `core`, not the pieces they are made of.

    Case: the TUI stops a container by itself, and the action is not logged.
    Affects: cli, tui
    How: the imports of both packages are walked with ast.
    """
    assert files_importing(PACKAGE / "cli", module) == set()
    assert files_importing(PACKAGE / "tui", module) == set()


def test_cli_loads_textual_only_when_needed():
    """The CLI does not import the TUI on starting.

    Case: every command, even `hdock ls`, takes longer because it loads Textual.
    Affects: cli
    How: the imports of every file in cli outside its functions are read with ast.
    """
    for file in (PACKAGE / "cli").rglob("*.py"):
        tree = ast.parse(file.read_text(encoding="utf-8"))
        tree.body = [node for node in tree.body if isinstance(node, ast.Import | ast.ImportFrom)]
        source = ast.unparse(tree)
        assert not imports_module(source, "hdock.cli", "textual"), file
        assert not imports_module(source, "hdock.cli", "hdock.tui"), file


def test_core_does_not_print_or_ask():
    """`core` does not write to the terminal or ask questions (R31).

    Case: a print left behind in core breaks the TUI's screen.
    Affects: core
    How: calls to print and input in core are searched for with ast.
    """
    for file in CORE.rglob("*.py"):
        calls = called_names(file.read_text(encoding="utf-8"))
        assert calls.isdisjoint({"print", "input"}), file


@pytest.mark.parametrize(
    "source",
    [
        "import hdock.core.process",
        "from hdock.core import process",
        "from hdock.core.process import run",
        "from . import process",
        "from .process import run",
        "def f():\n    from ..core import process as p",
    ],
)
def test_import_checker_detects_every_form(source):
    """The checker detects a forbidden import however it is written.

    Case: the architecture tests pass because they do not recognize a relative import.
    Affects: tests.unit.test_architecture
    How: sample code that imports process in six ways.
    """
    assert imports_module(source, "hdock.core", "hdock.core.process")


def test_call_checker_detects_nested_calls():
    """The checker detects print and input inside functions.

    Case: the R31 test only looks at the top level of the file and never fails.
    Affects: tests.unit.test_architecture
    How: sample code with both calls inside a function.
    """
    source = "def f():\n    print(input())"
    assert called_names(source) == {"print", "input"}
