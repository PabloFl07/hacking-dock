# User manual

> ⚠️ **`hdock` is not yet suitable for real engagements.** It does not check what you test against the scope, and data is stored unencrypted. Use it only with labs and machines of your own.

1. [Concepts](#1-concepts)
2. [Install, update and uninstall](#2-install-update-and-uninstall)
3. [Prepare an image](#3-prepare-an-image)
4. [Work on an engagement](#4-work-on-an-engagement)
5. [Finish: archive and delete](#5-finish-archive-and-delete)
6. [Where the data is stored](#6-where-the-data-is-stored)
7. [The command log](#7-the-command-log)
8. [Configuration and customization](#8-configuration-and-customization)
9. [The terminal interface](#9-the-terminal-interface)
10. [Troubleshooting](#10-troubleshooting)
11. [Quick reference](#11-quick-reference)

## 1. Concepts

| Term | What it is |
|---|---|
| **Mode** | A list of tools. For now only `light` exists: `nmap`, `dig`, `whois` and `netcat`, plus the common utilities (`curl`, `git`, `jq`, `tmux`, `vim`…) |
| **Image** | Kali with the tools of a mode, as they were on the day you built it. It never changes |
| **Engagement** | A container and a working directory with the same name |
| **Workspace** | That working directory. It lives on your machine, and inside the container it is `/workspace` |

The container is disposable and the workspace is not: **only what you save in `/workspace` is kept.**

## 2. Install, update and uninstall

You need Linux, [uv](https://docs.astral.sh/uv/) and Podman 5.0 or later. From the repository directory:

```bash
uv tool install .
hdock setup
```

If your terminal cannot find `hdock`, run `uv tool update-shell` and open a new one. Always use your own user, without `sudo`.

### `hdock setup`

Checks your machine and offers fixes. It shows the commands of each one and asks before running them. You can repeat it whenever you like; with `--check` it only looks.

| Check | If it fails |
|---|---|
| `podman`, `passt` and `newuidmap` | Essential. On Arch and its derivatives it offers to install them; on other distributions it says which ones are missing |
| Podman 5.0 or later | Essential. You have to update it yourself |
| Ranges in `/etc/subuid` and `/etc/subgid` | Essential. It offers to add them. The fix stops the running containers |
| `hdock`'s directories and their permissions | It offers to create them and close them to other users |
| 10 GB free for the images | Only a warning |
| A [Nerd Font](https://www.nerdfonts.com/) installed | Only a warning: without one, the prompt does not show its icons properly. Your terminal must also be configured to use it |

### Update

After pulling the repository changes: `uv tool install --reinstall .`

### Uninstall

`uv tool uninstall hdock`. It does not delete your engagements, containers or images.

## 3. Prepare an image

```bash
hdock build light
hdock images
```

```
TAG                       MODES  CREATED           SIZE    ID
hdock:light-2026.12.23.2  light  2026-12-23 16:49  404 MB  20e6af8879d0
hdock:light-2026.12.23    light  2026-12-23 15:52  404 MB  abaec777292a
```

- It downloads today's versions, so it needs network access and takes a few minutes.
- The tag includes the date. If you build another one on the same day, it adds `.2`, `.3`…
- A new image does not change the earlier ones or the engagements that use them.
- Build it right before starting an engagement. `hdock create` warns you if it is more than 7 days old.

| Option | What it is for |
|---|---|
| `--verbose` | See all of Podman's output. Without it, if something fails you are shown the last 30 lines |
| `--base-digest sha256:…` | Start from a specific Kali image. The packages are still today's |
| `--cache` | Reuse earlier layers. For development only: the date in the tag is no longer the date of the packages |

> **Be careful with `podman system prune -a`:** it deletes the stopped containers and the images that are left without one. An image cannot be recovered, because another build would have the packages of that day, and without it its engagements cannot be started again. Their files are kept.

## 4. Work on an engagement

### Create it

```bash
hdock create lab-demo --modes light --description "Test lab"
```

- The name has 3 to 40 characters: unaccented lowercase letters, digits and hyphens, with no hyphen at the start or the end.
- `--modes` uses the newest image with those modes. To choose another one, use `--image` with its tag or its ID: `--image light-2026.12.23` or `--image abaec777292a`.
- The container stays stopped until you open a shell. If anything fails, nothing is left half done.
- `--scope FILE` copies a `scope.yaml` that you have already prepared. If there is any mistake in it, nothing is created.

`start` and `shell` check `engagement.yaml` and `scope.yaml`, and refuse if there is anything wrong. They list everything to fix at once. Texts with control characters are not accepted, because they could change your terminal on being shown.

### Create an audit

```bash
hdock create acme-web --modes light --type audit --authorization signed.pdf --scope scope.yaml
```

It asks for the client, the dates, the signed document, who signs it and an emergency contact. `--client`, `--start`, `--end` and `--authorization` avoid their questions.

- **Press `Enter` to leave anything empty.** You can [fill it in later](#change-the-details). Until it is complete, the audit does not start.
- **The signed document is not copied.** Only its name and its SHA-256 are stored. `Tab` completes its path, and you can also drag the file to the terminal.
- **The scope needs** at least one target, and the days, hours and time zone of the window.
- Before the start date, or after the expected end, `start` and `shell` warn you and log it, but go on.
- Without a terminal it asks nothing, and leaves empty whatever is missing.

### Change the details

```bash
hdock edit acme-web                              # client, dates, authorization, description…
hdock edit acme-web --authorization signed.pdf   # only the signed document
```

It opens a copy of `engagement.yaml` in your editor, in the same way as [the scope](#change-the-scope): it shows you the differences, asks before saving, and lets you go back if there is a mistake. It works at any moment, with the container running too.

- **Some fields are only changed by `hdock`:** the type, the image, the status, and the creation and closing dates.
- **Each change is recorded** in `logs/management.log`, with the value before and after. `hdock` does not notice what you change directly in the file.
- **`--authorization` rewrites the file**, so the comments in it are lost. The form of the [terminal interface](#9-the-terminal-interface) does the same.
- If `engagement.yaml` is damaged, this command can still open it.

### Change the scope

```bash
hdock scope acme-web                                          # see it, and whether it is valid
hdock scope acme-web --edit --reason "The client adds a server"
```

`--edit` opens a copy in your editor: the one in `$VISUAL` or, without it, in `$EDITOR`. If your editor opens in its own window, it needs the option to wait, as in `code --wait`. When you close it, it shows you the differences and asks before saving. If there is a mistake, you can go back to the editor; if an audit is only missing something, it is saved, but it does not start until it is complete.

You can also edit `scope.yaml` directly. Then `start` and `shell` show you what has changed and ask why, also in the terminal interface. A script cannot answer, so there they refuse until you record it:

```bash
hdock scope acme-web --reason "The client adds a server"
```

- **The reason is needed from the first start.** Before that nothing could be tested, so you can fill in the scope without explaining it.
- **Every version is kept** in `logs/scope/`, and `logs/management.log` says when each one was recorded, by whom and why. That is how you know what applied in each session.
- **The copy is in memory**, in `$XDG_RUNTIME_DIR`, and is deleted when you finish, or if you close the window. Your editor may keep its own copies somewhere else, such as undo history or swap files.
- Like the other logs, these can be changed from inside the container.

**An application** (`type: app`) can be a URL or any other name:

- A URL needs its scheme, such as `https://www.example.com/panel`. It is compared with the domains, addresses and ranges: excluding `www.example.com` also excludes its URLs.
- Excluding a URL excludes what hangs from it: `/admin` includes `/admin/users`, but not `/administrator`. `http` and `https` are different, and so is each port.
- Any other name, such as `com.example.app`, is only compared with others that are the same. That includes a domain on its own: for `www.example.com`, use `type: domain`.

### Open a shell

```bash
hdock shell lab-demo
```

It starts the container if needed and takes you to `/workspace`. You can open several at once, from other terminals.

Inside you are root, but only in the container: on your machine that is equivalent to your own user, and the files you create in `/workspace` are yours.

When you leave with `exit`, the container **keeps running**, along with anything you left running in it.

### Stop and continue another day

```bash
hdock stop lab-demo     # stop the container and close all its shells
hdock shell lab-demo    # start it again and pick up where you left off
```

`hdock start` starts it without opening a shell. After you restart your machine, containers show as stopped.

If the container was deleted, both create another one with the same image and warn you: your files in `/workspace` are still there, but anything outside it is lost. If that image no longer exists, they refuse.

### See the existing ones

```bash
hdock ls
hdock ls -s     # add the size and last change of each one
```

| State | Meaning |
|---|---|
| `running` | The container is running |
| `stopped` | The container exists, but it is stopped |
| `no container` | Only the directory is left, after `hdock rm` or a cleanup with Podman. `hdock start` creates the container again if its image still exists |
| `no workspace` | There is a container, but its directory is missing or the one there is not `hdock`'s. You can stop it and delete it |

### Reach its files

```bash
cd "$(hdock path lab-demo)"
```

`hdock path` shows where the files of an engagement are, and nothing else. Keep the quotes: without them, if there is an error `cd` takes you to your home directory. In the terminal interface, `o` opens the directory in your [file manager](#choose-the-file-manager), and `t` shows [all its files](#the-files-of-an-engagement).

> **Be careful with what the container writes.** File managers read the files to show previews of them. If you do not trust something, look at it from inside the container.

### What to keep in mind inside

- **Network traffic goes out through your machine (NAT).** There is no layer 2 access: no ARP and no Wi-Fi.
- **`nmap` does a *connect scan* (`-sT`)** instead of SYN, because it has no permission to use raw sockets.
- **Your machine's proxy variables are not copied** to the container.
- **Anything you install with `apt` is lost when the container is deleted**, and its version is not recorded.

## 5. Finish: archive and delete

| I want to… | Command | Container | Data |
|---|---|---|---|
| Save a copy | `hdock archive ID` | Offers to delete it | Zip, and offers to delete the data |
| Remove only the container | `hdock rm ID` | Deleted | Kept |
| Delete everything without a copy | `hdock rm ID --data` | Deleted | Deleted |
| Review the ones that no longer have a container, and [what was left halfway](#if-it-is-interrupted) | `hdock prune` | — | Asks one at a time |

**To delete data you have to type the name of the engagement.** No option skips this, and it cannot be undone:

```
lab-demo
  Created:     3 days ago
  Last change: 2 hours ago
  Contents:    6 files, 1.8 KB
  Directory:   /home/user/.local/share/hdock/workspaces/lab-demo
Warning: all its contents will be deleted, and this cannot be undone.
To delete it, type its name; to keep it, press Enter:
```

### Archive

```bash
hdock stop lab-demo
hdock archive lab-demo
hdock archive lab-demo --dest /media/usb
```

- The container must be stopped, so that files do not change halfway through.
- It creates `lab-demo-<date>T<time>.zip` in Downloads, in the `archive_dir` directory of the [configuration](#8-configuration-and-customization), or in the one you specify. It never overwrites another file.
- It checks that the zip is identical to the original before offering to delete anything, and shows its SHA-256.
- **The zip is not encrypted.**
- File names that are not UTF-8, common in files that come from Windows, do not fit in a zip. They are written with their strange bytes visible, such as `shot\xe9.png`, and `archive` lists them. The original files do not change.
- It does not save what is in the container outside `/workspace`.

To look inside a zip, extract it wherever you like. If you extract it with its original name into the workspaces directory, `hdock ls` shows it as `no container`.

### If it is interrupted

If the window is closed or the power goes while archiving or deleting, a hidden zip or directory with data of the client may be left behind. `hdock ls` and the terminal interface tell you, and `hdock prune` shows each one, with its path, size and age, and offers to delete it. What changed less than 10 minutes ago is not shown, because it may still be under way.

### After `hdock rm`

The directory is still there and its name is still taken. `hdock start ID` creates another container with the same image, which is also how to start from a clean one. To free the name, archive it or delete it.

## 6. Where the data is stored

| Path | Contents |
|---|---|
| `~/.local/share/hdock/workspaces/` | One directory per engagement |
| `~/.local/share/hdock/shared/` | Anything you want available in every engagement. Inside it is `/shared`, read-only |
| `~/.local/share/hdock/workspaces.log` | What was archived or deleted, when it started and how it ended, and the path and SHA-256 of each zip |
| `~/.config/hdock/config.toml` | Configuration, optional |

Each engagement contains:

| Path | Contents |
|---|---|
| `.hdock` | Identifies the directory as `hdock`'s. Do not change or delete it |
| `engagement.yaml` | Name, type, description, dates and the exact image it uses. In an audit, also the client and the authorization |
| `scope.yaml` | What may be tested, what may not, and when. It starts empty, with examples |
| `notes/` | Your notes. In `findings/` there is a template to copy |
| `evidence/` | Screenshots, tool output and files |
| `logs/history/commands.jsonl` | The shell commands |
| `logs/management.log` | What you do with `hdock`, and who does it: create, start, stop, change the details or the scope… |
| `logs/scope/` | Each version of `scope.yaml`, named after its SHA-256 |

`hdock` only touches the directories it has created. If you put one of your own there, or copy or rename an engagement, it warns you that it is not a workspace of its own and ignores it.

## 7. The command log

Each command leaves two lines in `logs/history/commands.jsonl`, one when it starts and one when it ends:

```json
{"event":"start","id":"20261223T184424-4678-1","ts":"2026-12-23T18:44:29+01:00","cwd":"/workspace","cmd":"nmap --version"}
{"event":"end","id":"20261223T184424-4678-1","ts":"2026-12-23T18:44:29+01:00","exit_code":0}
```

The `id` is the session and the command number. A `start` line without its `end` means that the session was cut off, unless the command is `exit` itself.

To see the commands with their time, from the engagement's directory:

```bash
jq -r 'select(.event == "start") | .ts + "  " + .cmd' logs/history/commands.jsonl
```

### Its limits

- **It stores the passwords** you type as arguments of a command.
- **It does not see what happens inside another program**: a `bash` shell, a script or a remote session. Only the command that opened it is recorded.
- **It does not store the output** of the commands. If you need it, redirect it to `evidence/`.
- **It can be modified**: inside you are root, so it does not prove that nobody has tampered with it.
- Inside `tmux` it does log the commands, but with a different session identifier.

If `logs/` or something in it is deleted, the next command that logs anything creates it again, warns you and notes down `logs_restored` in `management.log`. What was there is lost. Without the record of the scope, `start` and `shell` ask you for a reason again.

If you see `LOG NOT AVAILABLE`, the log could not be written. Check that `logs/history/` exists and that there is disk space left.

## 8. Configuration and customization

### Put your name in the logs

`hdock` signs its log with your user name. To use another one, add it to `~/.config/hdock/config.toml`:

```toml
operator = "A. Person"
```

### Use other directories

Create `~/.config/hdock/config.toml` with the keys you want to change:

```toml
workspaces_dir = "~/engagements"
shared_dir = "~/engagements-shared"
archive_dir = "~/engagements-archive"     # it has to exist
```

Paths must be absolute or start with `~`. Change them before creating engagements: `hdock` does not move existing ones, and their containers would keep using the previous directory.

### Choose the file manager

The terminal interface opens directories with the one your desktop has chosen, through `xdg-open`. To use another one:

```toml
file_manager = "nautilus"
```

It can have options, and the directory goes at the end. One that works inside a terminal needs a terminal to open in: `"kitty yazi"`.

### Your aliases and scripts

Whatever you put in `~/.local/share/hdock/shared/` is available in every engagement, without rebuilding the image:

| On your machine | Effect inside |
|---|---|
| `shared/zsh/*.zsh` | Loaded every time a shell opens. For aliases and settings |
| `shared/bin/` | Its executables can be called by name. They do not replace the system's |

Avoid aliases for auditing tools: the log stores what you type, not the options the alias adds.

## 9. The terminal interface

```bash
hdock tui
```

It shows the engagements, the images and the details of the selected engagement, and does the same as the commands. `setup` and `prune` are only available as commands. The terminal needs at least 80 columns and 24 rows.

| Key | What it does | When |
|---|---|---|
| `Enter` | Opens a shell, starting the container if needed. On leaving it, you are back in the interface | `running`, `stopped`, `no container` |
| `s` | Starts the container, creating it again if it was deleted | `stopped`, `no container` |
| `x` | Stops the container and closes its shells, without asking | `running` |
| `e` | Changes [its details](#prepare-an-audit) in a form | `running`, `stopped`, `no container` |
| `p` | Shows what is permitted: its scope. `e` there opens it in your editor | `running`, `stopped`, `no container` |
| `t` | Shows [its files](#the-files-of-an-engagement) as a tree | `running`, `stopped`, `no container` |
| `o` | Opens its directory in your file manager | `running`, `stopped`, `no container` |
| `a` | Archives to a zip, and offers to delete the engagement | `stopped`, `no container` |
| `d` | Deletes the container and the data, after typing the name. If the directory is missing or is not `hdock`'s, only the container | Always |
| `n` | Creates an engagement | Always |
| `b` | Builds an image. During a build, shows its output | Always |
| `l` | Shows or hides the output of the build | After starting a build |
| `c` | Cancels the build | During a build |
| `/` | Filters the engagements | Always |
| `Esc` | Removes the filter, or closes a dialog without doing anything | Always |
| `i` | Switches between engagements and images | Fewer than 110 columns |
| `Tab` | Moves to the next panel | Always |
| `j`, `k`, arrows | Move the selection | In a list |
| `Shift+P` | Lists everything you can do at that moment | Always |
| `q` twice | Quits. The second one has to come within 3 seconds | Always |
| `Ctrl+Q` | Quits at once | Always |

- **The filter** looks for the text in the ID, the description, the state and the modes, ignoring case and accents: `web`, `running`, `light`… `Enter` goes back to the list with the filter on.
- **`Shift+P`** also has `Delete only the container`, which keeps the data like `hdock rm ID`.
- **If you quit halfway through something**, the terminal waits for it to finish. A build is cancelled instead, after asking you.

### Prepare an audit

1. `n` creates it: choose the type `audit`. Its form opens next, and you can close it and go on later with `e`.
2. Fill in the form. Leave empty what you do not know yet. `→` accepts the path that is suggested for the signed document. In a lab, the form only has the description.
3. `p` and then `e` open the scope in your editor. When you close it, you see the differences and choose whether to save them.
4. `s` or `Enter` start it.

The details of the engagement say what is left, as in `Not ready: 4 things missing`. If you start it before that, it lists everything and takes you to where it is written. If you changed `scope.yaml` directly, it shows you the differences, asks why and goes on.

### The files of an engagement

`t` shows what there is in the directory of the selected engagement, with the size of each file and when it was last changed:

```
▼ ~/.local/share/hdock/workspaces/lab-demo
├── ▼ evidence
│   ├── nmap.xml  12.3 KB, 3 hours ago
│   └── ▼ shots  empty
├── ▼ logs
│   └── management.log  1.1 KB, 3 hours ago
└── scope.yaml  884 B, 1 day ago
```

| Key | What it does |
|---|---|
| `↑` `↓`, `k` `j` | Move |
| `Enter`, `Space` | Fold or unfold a directory |
| `o` | Opens the selected directory in your file manager. On a file, the directory it is in |
| `r` | Reads everything again. The tree does not refresh by itself |
| `Esc` | Goes back |

- With more than 200 items, only the first level is shown, and each directory is read when you unfold it. Of each one, the first 1000 items are shown.
- Links are shown with their target (`name → target`), but never followed: the container could point them at any directory of yours.
- `hdock` does not open the files themselves, because the container may have written them.

## 10. Troubleshooting

**`There is no image with the modes: light`**
Build it with `hdock build light`.

**`The workspace … already exists` when creating an engagement**
The name is taken, perhaps by one that no longer has a container. To go on with it, use `hdock start ID`. Otherwise use another name, or free it with `hdock archive` or `hdock rm ID --data`.

**`… has no container, and its image no longer exists`**
The image was deleted, and another build would not be the same. The files are still in the workspace: archive them, or copy what you need to a new engagement.

**`… is not an hdock workspace`**
The directory lacks the `.hdock` file, or the file does not match its name. If you renamed the directory, give it back its original name. If it is one of your own, move it somewhere else.

**`the container was not created for the directory that now has its name`**
You replaced the directory with another one of the same name. Put the original back, or delete the container with `hdock rm ID`.

**`there are files your user cannot read or delete`**
A program in the container left them that way. The message itself includes the commands that fix it; run them and try again.

**The prompt icons look like squares**
Configure a Nerd Font in your terminal. Installing it is not enough.

**I cancelled a build with Ctrl+C**
No image is created, but Podman leaves behind an intermediate container that takes up disk space. `hdock` does not delete it, because it could belong to another build of yours. Check that you have none in progress and run:

```bash
podman ps -a --external        # look for kali-rolling-working-container, with status Storage
podman rm --force <ID>
```

**Any other error**
Run the command again with `--debug` right after `hdock`, to see the full traceback: `hdock --debug ls`.

## 11. Quick reference

| Command | What it does |
|---|---|
| `hdock setup [--check]` | Checks your machine and offers fixes |
| `hdock build MODES [--verbose] [--base-digest D] [--cache]` | Builds an image |
| `hdock images` | Lists the images |
| `hdock create ID [--modes M] [--image I] [--description T] [--scope F]` | Creates an engagement. Needs `--modes` or `--image` |
| `hdock create ID --type audit [--client T] [--start D] [--end D] [--authorization F] …` | Creates an audit, asking for the rest of its details |
| `hdock start ID` | Starts the container, or creates it again with the same image if it was deleted |
| `hdock shell ID` | Opens a shell. Starts the container if needed |
| `hdock stop ID` | Stops the container and closes its shells |
| `hdock edit ID` | Edits the details, checks them and records the change |
| `hdock edit ID --authorization F` | Changes the signed document of an audit |
| `hdock scope ID` | Shows the scope and checks it |
| `hdock scope ID --edit [--reason T]` | Edits the scope, checks it and records the change |
| `hdock scope ID --reason T` | Records a change made by hand |
| `hdock ls [-s]` | Lists the engagements |
| `hdock path ID` | Shows where its files are |
| `hdock archive ID [--dest DIR]` | Saves the data to a zip and offers to delete the engagement |
| `hdock rm ID [--yes]` | Deletes the container and keeps the data. `--yes` does not ask |
| `hdock rm ID --data` | Deletes the container and the data |
| `hdock prune` | Reviews the engagements without a container, and what was left halfway, one at a time |
| `hdock tui` | Opens the [terminal interface](#9-the-terminal-interface) |
| `hdock --version` | Shows the version |

| Exit code | Meaning |
|---|---|
| 0 | Success |
| 1 | The operation failed, or you answered no |
| 2 | Incorrect use: invalid name, mode that does not exist, no terminal… |
| 3 | The machine is not ready. Run `hdock setup` |
| 130 | Cancelled with Ctrl+C |
