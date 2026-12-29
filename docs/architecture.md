# Architecture and design

How `hdock` is built and why. To use it, read the [manual](usage.md).

1. [Goals](#1-goals)
2. [Overview](#2-overview)
3. [The code](#3-the-code)
4. [The image](#4-the-image)
5. [The container](#5-the-container)
6. [The workspace](#6-the-workspace)
7. [The logs](#7-the-logs)
8. [Operations that leave nothing half done](#8-operations-that-leave-nothing-half-done)
9. [Errors](#9-errors)
10. [Main decisions](#10-main-decisions)
11. [Security: what it protects and what it does not](#11-security-what-it-protects-and-what-it-does-not)
12. [Tests](#12-tests)
13. [Extending it](#13-extending-it)
14. [What is missing](#14-what-is-missing)

## 1. Goals

- **Separation:** nothing in one engagement touches another.
- **Reproducibility:** the exact image used for each one is known, and it does not change midway.
- **Traceability:** there is a record of what was run and when.
- **Care with data:** `hdock` only modifies or deletes what it has created, and never deletes data out of habit.

It is meant for one person, on a Linux machine. It does not automate tests or attacks: it is the environment where the work is done.

## 2. Overview

```mermaid
flowchart LR
    toml["Tool lists<br/>(TOML)"] -->|hdock build| image["Image<br/>hdock:light-2026.12.23"]
    image -->|hdock create| a["Container<br/>hdock-lab-a"]
    image -->|hdock create| b["Container<br/>hdock-lab-b"]
    wa[("workspaces/lab-a")] <-->|read and write| a
    wb[("workspaces/lab-b")] <-->|read and write| b
    shared[("shared/")] -->|read-only| a
    shared -->|read-only| b
```

There is no running service and no database. The state is split between two places:

| Data | Where it lives |
|---|---|
| Whether a container exists or is running | In Podman, which is asked every time |
| What each image and container is | In its labels, `io.hdock.*` |
| Engagement data | In its workspace |

The running state is not stored because it would become wrong after restarting the machine or running `podman stop` by hand.

## 3. The code

```
src/hdock/
├── constants.py       # name, prefixes and limits
├── text.py            # how both interfaces write dates, sizes and results
├── cli/               # command line (Typer): input, questions and output
│   ├── main.py        # index of commands, general options and errors
│   ├── preparation.py # setup, build and images
│   ├── daily.py       # create, start, shell, stop, ls, path and tui
│   ├── edit.py        # edit
│   ├── scope.py       # scope, and its questions before starting
│   ├── editing.py     # the steps that edit and scope --edit share
│   ├── cleanup.py     # rm, archive and prune
│   ├── console.py     # writing, asking and cancelling
│   ├── line_editor.py # questions with arrows and Tab
│   └── arguments.py   # arguments that several commands take
├── tui/               # terminal interface (Textual)
│   ├── app.py         # application, theme and quitting
│   ├── main_screen.py # keeps the data up to date and connects everything else
│   ├── data.py        # what is read from core each time
│   ├── tables.py      # the two lists, and the filter
│   ├── detail.py      # the selected engagement, and the actions of each state
│   ├── build.py       # a build under way and its panel
│   ├── flows.py       # what is done with an engagement, step by step
│   ├── preparation.py # the same, for its details, its scope and what prevents starting
│   ├── actions.py     # the actions under way and their threads
│   ├── files_screen.py # the files of an engagement, as a tree
│   ├── details_screen.py # the form with its details
│   ├── scope_screens.py # its scope, and accepting a change
│   ├── dialogs.py     # messages and questions
│   ├── new_dialogs.py # building an image and creating an engagement
│   ├── delete_dialogs.py # archiving and deleting
│   ├── terminal.py    # the shell, the editor, and what is written without the interface
│   ├── palette.py     # command palette
│   ├── widgets.py     # what the panels share
│   └── hdock.tcss     # styles
├── core/              # all the logic
│   ├── creation.py    # creates an engagement, or leaves nothing
│   ├── engagements.py # start, stop, open a shell and delete the container
│   ├── inventory.py   # which engagements there are, and in which state
│   ├── readiness.py   # whether an engagement can be started
│   ├── workspaces.py  # directories: measure, archive and delete
│   ├── containers.py  # the container of an engagement
│   ├── markers.py     # .hdock: which directories are hdock's
│   ├── metadata.py    # engagement.yaml: reads, checks and writes it
│   ├── metadata_changes.py # changes it once created, and records each change
│   ├── metadata_form.py # its details as the texts of a form
│   ├── scope.py       # scope.yaml: reads and checks it
│   ├── scope_versions.py # recorded versions of the scope, and what has changed
│   ├── scope_draft.py # edits the scope and records the version that results
│   ├── drafts.py      # private copy of a file while it is edited
│   ├── urls.py        # what a URL of the scope reaches
│   ├── documents.py   # YAML of the workspace, read without trusting it
│   ├── files.py       # what there is in a workspace, for the tree
│   ├── confined.py    # files below a workspace, without following links
│   ├── safe_text.py   # texts that cannot send codes to the terminal
│   ├── typed_paths.py # paths as the user types them, and how they go on
│   ├── zips.py        # writes a zip and checks it
│   ├── images.py      # build and find images
│   ├── tools.py       # reads and validates the tool lists
│   ├── host.py        # setup's checks and fixes, and the user's editor and file manager
│   ├── podman.py      # translates operations into Podman commands
│   ├── process.py     # runs external programs
│   ├── paths.py       # paths and configuration
│   ├── journal.py     # management logs
│   ├── clock.py       # the present, in a single place
│   └── errors.py      # errors and exit codes
└── resources/         # Containerfile, tool lists, shell and workspace template
```

```mermaid
flowchart TD
    cli --> creation & engagements & workspaces & images & host & scope_draft & metadata_changes
    tui --> creation & engagements & workspaces & files & images & host & tools & scope_draft & metadata_form
    workspaces --> engagements & inventory & journal & zips
    scope_draft --> readiness & scope & scope_versions & drafts & host & journal
    metadata_form --> metadata_changes & metadata
    metadata_changes --> inventory & metadata & drafts & host & journal
    drafts --> documents
    creation --> containers & markers & images & metadata & scope & scope_versions & documents & journal
    engagements --> readiness & inventory & containers & images & podman & metadata & scope_versions & journal
    readiness --> inventory & metadata & scope & scope_versions & documents & journal
    inventory --> containers & markers & metadata
    containers --> markers & metadata & podman
    metadata --> scope & documents
    scope --> documents & urls
    files --> inventory & confined
    scope_versions --> journal & confined
    documents & journal --> confined
    images --> tools & podman
    host --> podman & process
    podman --> process
```

The diagram leaves out `paths`, `typed_paths`, `errors`, `constants`, `clock` and `safe_text`, which almost every module uses. For the interfaces it shows only the modules that do something: they also use others that only read or check data.

Rules, checked in `tests/unit/test_architecture.py`:

- `core` does not import Typer or Textual, **does not print and does not ask**. It returns data or raises errors, so that the CLI and the TUI share it.
- Only `process.py` imports `subprocess`, and only `podman.py` and `host.py` use `process.py`. The tests simulate that single point.
- The interfaces do not use `podman`, `containers`, `markers` or `journal`: what they need is in the modules above them.
- The CLI loads Textual only for `hdock tui`, so that the other commands start fast.

In addition, no program is run through a shell: arguments always go in a list. The resources live inside the package so that they are installed with it.

### The terminal interface

Each panel looks after its own data, and `main_screen.py` connects them. `core` blocks, so the TUI calls it from threads, which never touch the widgets: they send messages. Four cases are special:

- **The shell** runs in the main thread, with Textual suspended, because it needs the terminal.
- **The file manager** is started on its own: in another session, without the terminal, and nobody waits for it. It is only watched for two seconds, in case it fails.
- **The actions** use their own threads instead of Textual workers. On quitting, Textual cancels the workers that have not started yet, and the action would be lost. The command waits for them to finish.
- **The build** only adds lines to a queue, which its panel empties with a timer. That way it goes on while a shell is open. It is cancelled by raising an exception from its callback.

The data is read again every 5 seconds and after each action, but not under a dialog. The files are measured only when the selection or its state changes and on coming back from a shell, because it goes through all of them. It is never treated as markup, because `engagement.yaml` can be edited from the container.

## 4. The image

`hdock build` does this:

1. Reads the TOML files of `base` and of the requested modes, validates them and generates a `packages.txt`.
2. Downloads Kali and records its digest.
3. Runs `podman build` in a temporary directory, without a tag.
4. If it succeeds, gives the image the first free tag: `hdock:light-2026.12.23`, then `.2`, `.3`…

There is a single `Containerfile` for all modes:

| Step | Why |
|---|---|
| Starts from Kali **by digest** | The `latest` tag changes over time |
| Updates and installs everything in a single `RUN` | All packages come from the same `apt-get update` |
| Removes the file capabilities of every binary | A binary that asks for them without having them does not start. This happens to `nmap` |
| Installs Powerlevel10k and **checks the commit** | It is not in apt, and a git tag can be moved |
| Copies the shell configuration | Nothing is downloaded when the container starts |

Kali does not allow installing the packages of a past day. That is why what freezes the environment is **the built image, not the date**, and why the cache is not used: the tag would say "today" with old packages.

Images are recognized by their labels (`managed`, `modes`, `base-digest` and `built-at`), never by interpreting the tag.

## 5. The container

| Option | Why |
|---|---|
| Image by ID, with `--pull=never` | It never changes, and no other is downloaded without warning |
| No privileges and no published ports | Not needed for what is done today |
| Explicit `pasta` network | It does not depend on your Podman configuration |
| `--http-proxy=false` | Podman would copy the machine's proxy and silently divert the traffic |
| `--tz=local` | The times in the log match those of the machine |
| `--init` | Reaps orphaned processes and allows stopping right away |
| Workspace at `/workspace`, read and write | Only its own |
| `.hdock` mounted on top, read-only | It cannot be changed or deleted from inside |
| `shared/` at `/shared`, read-only | It is common to all of them: if it were writable, it would connect one to another |

The container runs `sleep infinity` and each shell enters with `podman exec`. This way several can be opened and closed without stopping it.

Inside, you work as root. With rootless Podman, that root is equivalent to your user, so the files belong to you.

## 6. The workspace

Its contents are described in the [manual](usage.md#6-where-the-data-is-stored). Two files belong to `hdock`, and the user writes `scope.yaml`:

- **`engagement.yaml`** stores the engagement data and the exact image: tag, ID, Kali digest and date. The user may change it too, except what only `hdock` knows.
- **`.hdock`** is the identity marker. It is written when the engagement is created and never changes:

```json
{"schema_version": 1, "uuid": "e6a45c18-…", "id": "lab-demo", "created_at": "2026-12-23T18:44:24+01:00"}
```

The marker answers two questions before anything is touched:

| Question | How it is checked | If not |
|---|---|---|
| Is this directory `hdock`'s? | The marker is valid and its `id` is the name of the directory | It is foreign: there is a warning, and it is not started, archived, deleted or written to |
| Does this container belong to this directory? | The `uuid` matches the container's `workspace-uuid` label | It is not started, to avoid working on another engagement's data. The container can still be stopped and deleted |

It is separate from `engagement.yaml` so that a damaged YAML does not prevent archiving or deleting the engagement.

## 7. The logs

All three are JSON Lines, with the time and its zone:

| Log | Who writes it | Contents |
|---|---|---|
| `logs/history/commands.jsonl` | The shell, with `logging.zsh` | Each command |
| `logs/management.log` | `core/journal.py` | `hdock`'s actions on the engagement, failed ones included |
| `workspaces.log`, outside the workspaces | `core/journal.py` | Archived and deleted workspaces: `started`, and then `ok` or `error`. It outlives the engagement |

The command log uses zsh's `preexec` and `precmd` hooks:

- It writes **two lines per command**, so that one cut off midway is recorded too.
- It is loaded last and its function goes first in `precmd`, to read the exit code before another plugin changes it.
- Each line is a single write, so two shells at once do not get mixed up.
- `hdock` generates the session identifier and records it in `management.log`. That is how the two logs are linked.

Nothing in `logs/` is reached through a link: from the container, `logs/` could be changed for one to a directory of the user's. `confined.py` opens each directory from the previous one, and an action that finds a link fails. The tree of files of the TUI is read in the same way, which is why it does not use Textual's `DirectoryTree`: that one follows links. A folder is also checked right before giving it to the file manager, but the container could still change it in the moment between the two.

If part of `logs/` is missing, `journal.restore` creates it again before the next action is logged, and records `logs_restored` with what was missing. `create` leaves everything there, so whatever is missing was deleted. A log that was emptied or cut is not noticed. Reading never creates anything.

Each line of `management.log` has the operator and the version of `hdock`.

**The scope** has a line in `management.log` for each version, with its SHA-256, the previous one, the operator and the reason. Its copy is in `logs/scope/<sha256>.yaml`. `start` and `shell` compare `scope.yaml` with the last one recorded:

| Situation | What they do |
|---|---|
| It is the same | Go on |
| It is different, and the container has never been started | Record it without a reason, and go on |
| It is different, and it has been started, or the log has no version | Stop. The CLI and the TUI show the differences, ask for the reason and try again; without a terminal, the error says which command records it |

`--edit` writes the copy, then `scope.yaml`, and the line last. If something fails halfway, the file is not the last version recorded, and the next start notices.

**The details** in `engagement.yaml` have an `edit` line for each change made with `hdock`, with the fields that change and their values before and after. `metadata_changes.save` is the only way to change them, from the editor, the form or `--authorization`: it reads the file again, and saves nothing if it is not the one the edition started from. Changes made directly in the file are allowed and not noticed.

In both files, **missing is not wrong**: what an audit still needs can be saved and only prevents starting it, while a mistake is never saved.

A logging failure is never silent:

- The shell does not open if it cannot be recorded.
- Data is not deleted if there would be no record of it.
- A command that is not logged shows a warning.
- An action that was done but not logged ends with an error.

## 8. Operations that leave nothing half done

| Operation | How |
|---|---|
| Create | Prepares the workspace in a temporary directory and gives it its name in one go. If it fails or you press Ctrl+C, it deletes only what that call created; the container, by the ID that Podman wrote |
| Create the container again | `start` does it if there is none, with the ID of the image in `engagement.yaml`, which has to be one of `hdock`'s, and the `uuid` of the marker. First it checks everything that could prevent starting. If it fails or you press Ctrl+C, it deletes only the new container |
| Archive | Writes under a provisional name, reads the zip back and compares the SHA-256 of each file. Only then does it give the zip its name. If the process dies, the `.partial` file is left |
| Delete | First it logs that it starts, then it deletes the container and the data, and lastly it logs the end. It renames the directory before emptying it, so that an interruption does not leave an incomplete one that looks fine. If the process dies, `.delete-…` is left |
| Build | Sets the tag at the end. A failed build leaves none |

**What an interruption leaves** is found by `workspaces.leftovers`: `.delete-*` and `.create-*` in the directory of the workspaces, and the zips whose path is in a `started` line, because `--dest` can be anywhere. `ls` and the TUI announce it, and `prune` offers to delete it. Signal handlers would not be enough: SIGKILL and a power cut cannot be handled.

**Podman runs in its own session**, except for the shell and for what needs the terminal. A Ctrl+C in an editor or while a shell opens does not reach a build that goes on in another thread; when it is hdock's, `process.stream` stops the program itself.

Archiving and deleting never follow symbolic links, and before starting they check that your user has permission over every file.

## 9. Errors

| Class | Code | When |
|---|---|---|
| `HdockError` | 1 | The operation failed. `PodmanError` and `JournalError` are special cases of it |
| `UsageError` | 2 | Incorrect use |
| `HostError` | 3 | The machine is not ready |

`core` raises them with a message that says what happened and what to do. The CLI shows them on stderr and exits with their code. The Python traceback only appears with `--debug`.

## 10. Main decisions

| Decision | Alternatives | Reason |
|---|---|---|
| Containers | Virtual machine, distrobox, the machine itself | A balance between lightness and separation. Distrobox shares too much with the machine |
| Podman only, rootless | Docker | No daemon and unprivileged by default. Maintaining two engines is not worth it |
| Kali | Arch with BlackArch, Debian, Parrot | Almost every tool in a single repository and tested together |
| A single `Containerfile` | A base image and an image per mode | Two images from different days would mix two states of Kali |
| Lists in TOML | Packages written in the `Containerfile` | Easy to review and to combine |
| A tag is never reused | Moving the tag of the day | It would no longer say which image each container was created from |
| `rm` keeps the data | Deleting everything | A frequent command should not delete data out of habit |
| Shell inside the image | Installing it when creating the container, or mounting the machine's | Starts right away, always the same, and without breaking the log |

## 11. Security: what it protects and what it does not

**It protects against:**

- Mixing the data of two engagements.
- Deleting data by mistake, or directories that are not `hdock`'s.
- The tools changing in the middle of an engagement without you noticing.

**It does not protect against:**

- **Hostile code inside the container.** It shares the kernel with your machine. For that, use a virtual machine.
- **Access to your disk.** Neither the workspaces nor the zips are encrypted.
- **Tampering with the logs.** Inside you are root and they can be edited.
- **Going out of scope.** `hdock` checks that the scope is well written and records its changes, but not what you test.

## 12. Tests

| Level | What it uses | Run with |
|---|---|---|
| Unit (`tests/unit`) | No Podman and no real system | `uv run pytest` |
| Integration (`tests/integration`) | Temporary files and a simulated Podman | `uv run pytest` |
| System (`tests/system`) | Real Podman and images | `uv run pytest -m podman` |
| Acceptance (`tests/acceptance`) | The complete walkthrough, with real Podman | `uv run pytest -m podman` |

`uv run pytest` spreads the tests over up to 12 processes. The ones that use real Podman always run in a single one, because they share an image: `tests/conftest.py` makes sure of it.

The ones that use real Podman work with `hdock-test` names and delete only what they create. `tests/benchmark.py` measures performance and marks whatever exceeds its limit.

## 13. Extending it

**Add a tool to a mode.** An entry in `resources/tools/<mode>.toml`, with the name of the package in Kali:

```toml
[[tool]]
name = "whois"
source = "apt"
```

**Add a mode.** A new file in that directory, with `description` and its tools. The name of the file is the name of the mode. For now, `apt` is the only supported source.

**Add a command.** The logic goes in `core`, and only the input and output in the module of `cli/` with similar commands. `cli/main.py` has the list of commands, in the order of the help. In the TUI, the actions of each state are in `ACTIONS`, in `detail.py`, the palette takes them from there, and what each one does is in `flows.py` or `preparation.py`. If it needs another Podman command, add it in `podman.py`.

## 14. What is missing

Planned, with no date:

- **Traceability:** session recording, network log, version inventory and closing with a manifest of hashes. The mandatory authorization and the recorded scope are already there. The rest is on hold while the existing code is reviewed.
- **Modes and security:** `web`, `wifi`, `ad` and `osint`, the machine's network when needed, and encrypted workspaces and archives.
- **Convenience:** graphical applications and published images.

Until all of this exists, and encryption above all, `hdock` is for labs only.
