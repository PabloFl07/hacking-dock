# CLAUDE.md

Python tool for managing containerized pentesting environments: one Podman container (Kali image) per engagement, with traceability, scope and evidence closing. Personal use, single user, for **authorized engagements**.

## Source of truth

- **`docs/drafts/diseno.md`** is the project plan and overrides anything else. Read it before any task that touches architecture, data model, CLI/TUI, images or logs.
- The specs of each task are in **`docs/drafts/features/<name>.md`**.
- If something you are about to do contradicts the plan or is not decided in it, **do not decide on your own**: ask (see "Workflow").

## Stack

- Python 3.12, managed with **uv**. Never `pip install`: always `uv add` / `uv add --dev`.
- **Typer** for the standalone, scriptable commands.
- **Textual** for the TUI.
- **Podman** as the only container engine (no Docker).
- **Kali** base image (`kalilinux/kali-rolling`), frozen by digest.

## Commands

```bash
uv run ruff check .            # lint
uv run ruff format .           # format
uv run pytest                  # tests
uv run pre-commit run --all-files
```

All four must pass before a task is considered finished.

## Architecture (checkable rules)

```
src/<project>/
├── core/   # all the logic
├── cli/    # Typer: only calls core
└── tui/    # Textual: only calls core
```

- `core` **does not import** anything from `typer` or `textual`.
- `cli` and `tui` **contain no logic**: they translate user input into calls to `core` and show the result.
- Every call to `podman` goes through **a single module** in `core` that wraps `subprocess`. The rest of the code never calls `subprocess` directly. This is how it is simulated in the unit tests.
- Slow operations (`podman build`, etc.) in the TUI run as Textual *workers*, without blocking the interface.

## Code style (mandatory)

- **No f-strings.** Use `.format()` or concatenation.
- **No ternary expressions.** Full `if/else` blocks.
- `pathlib` instead of `os.path`.
- `subprocess` always with a list of arguments, **never `shell=True`**.
- Type hints on the public functions of `core`.

## Workflow

Follow this workflow in **every** development task, however small:

1. **Prior questioning** with the `grill-me` skill, based on `docs/drafts/diseno.md`. Only ask about what is not decided.
2. **Mini-spec** with decisions, acceptance criteria, out of scope and open decisions. In the prompt if the task is small, in `docs/drafts/features/<name>.md` if it is a feature.
3. If a decision **contradicts the plan or affects more than this task**, `docs/drafts/diseno.md` is updated, not just the mini-spec.
4. **Development** with the mini-spec as the main context.
5. **Tests** with the `write-tests` skill.
6. **Verification** with the `verify-task` skill against the acceptance criteria.

Do not add functionality that is not in the mini-spec. If you see something worth doing, propose it at the end instead of doing it.

## Permissions

- You have the user's permission for any operation related to this project, without asking for confirmation: running commands and tests, using Podman, and creating or deleting `hdock` containers and images. This takes precedence over the rules in this file that say to ask before an operation.
- It does not change the design decisions, which you must still ask about (see "Workflow"), or the blocks in `.claude/settings.json`.

## Tests

- Mandatory docstring format (first line + `Case` / `Affects` / `How`) and pyramid level: see the `write-tests` skill.
- Unit tests **never** run `podman` or touch the real system: the module that wraps `subprocess` is simulated.
- Tests that do need real Podman are marked with `@pytest.mark.podman` and do not run by default.

## Security and data

- **Never** real client data in the repo, the tests or the examples: documentation IPs (`192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`), `example.com`/`.test` domains, made-up names.
- Do not read, copy or show the contents of engagement workspaces, `.age` files, `.ovpn` keys or `secrets/` directories.
- Do not run `podman` against containers or images you did not create in the task, or delete existing images or containers without asking.
- This tool is infrastructure for authorized engagements: do not add attack functionality, only environment management.
