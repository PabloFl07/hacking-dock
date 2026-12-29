# hdock

Podman containers for security engagements, with its own Kali image: one container and one working directory per engagement, and a log of the commands you run inside.

> ⚠️ **Not yet suitable for real engagements.** It does not check authorization or scope, and data is stored unencrypted. Use it only with labs and machines of your own.

> ⚠️ **Rough to use.** User experience is not a priority yet, so the application may be inconvenient to use.

- **Separate:** each engagement has its own container and directory, and cannot see the others'.
- **Frozen:** the image does not change once built, so the tools are the same from start to finish.
- **Logged:** every shell command is saved with its time and exit code.
- **Rootless:** it runs Podman as your user, and the files you create inside are yours outside.

## Installation

You need Linux, [uv](https://docs.astral.sh/uv/) and rootless Podman 5.0 or later. To see the prompt icons properly, your terminal must use a [Nerd Font](https://www.nerdfonts.com/).

From the repository directory:

```bash
uv tool install .
hdock setup
```

`hdock setup` checks your machine and offers fixes. It shows each command and asks before running it.

## Getting started

```bash
hdock build light                       # build the image; takes a few minutes
hdock create lab-demo --modes light     # create the working directory and the container
hdock shell lab-demo                    # open a shell inside
```

Inside the container, save everything you want to keep in `/workspace`:

```bash
nmap --version
echo hello > /workspace/notes/test.txt
exit
```

Back on your machine:

```bash
hdock ls                                # list the engagements
hdock stop lab-demo                     # stop the container
hdock archive lab-demo                  # save the data to a zip and offer to delete the engagement
```

`hdock COMMAND --help` explains each command and gives examples.

## Documentation

- [User manual](docs/usage.md): every command, where the data is stored, configuration and troubleshooting.
- [Architecture and design](docs/architecture.md): how it is built and why.

## Development

```bash
uv sync                               # set up the environment
uv run hdock --help                   # run the code in the repository
uv run pytest                         # fast tests, without Podman
uv run pytest -m podman               # tests with real Podman; they need network access
uv run python tests/benchmark.py      # performance diagnostics
uv run pre-commit run --all-files
```

The Podman tests and the diagnostics use their own names (`hdock-test`) and do not touch your engagements.
