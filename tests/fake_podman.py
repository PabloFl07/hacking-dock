"""Fake Podman with memory. Replaces the functions of `core.process`.

It only understands the commands and options hdock uses: any other fails the test.
"""

import json
from pathlib import Path

import pytest

from hdock.core.process import Result

DIGEST = "sha256:" + "d" * 64
KNOWN_TERMINALS = ("xterm-256color", "tmux-256color")

# Options with and without a value that each command accepts.
_OPTIONS = {
    "version": ({"--format"}, set()),
    "info": ({"--format"}, set()),
    "system migrate": (set(), set()),
    "pull": (set(), set()),
    "image inspect": ({"--format"}, set()),
    "images": ({"--format"}, set()),
    "build": ({"--iidfile", "--build-arg", "--label"}, {"--no-cache"}),
    "tag": (set(), set()),
    "create": (
        {
            "--cidfile",
            "--name",
            "--hostname",
            "--pull",
            "--network",
            "--tz",
            "--http-proxy",
            "--mount",
            "--env",
            "--label",
        },
        {"--init"},
    ),
    "ps": ({"--format", "--filter"}, {"--all"}),
    "container inspect": (set(), set()),
    "start": (set(), set()),
    "stop": (set(), set()),
    "rm": (set(), {"--force"}),
    "exec": ({"--workdir", "--detach-keys", "--env"}, {"--interactive", "--tty"}),
}


class FakePodman:
    def __init__(self):
        self.images = []
        self.containers = []
        # Commands received, without "podman", and other programs run.
        self.calls = []
        self.other_calls = []
        # Command -> `Result` it fails with, without doing anything.
        self.failures = {}
        # Commands that finish their work and then receive Ctrl+C.
        self.interrupted = set()
        # Command -> function called right before running it.
        self.before = {}
        # Other program -> function that receives its arguments and returns a `Result`.
        self.programs = {}
        self.podman_version = "6.2.1"
        self.storage = "/"
        self.build_lines = ["STEP 1/9", "@hdock Installing packages", "Unpacking nmap"]
        self.build_context = {}
        self.shell_environment = None
        self.shell_exit_code = 0
        self._ids = 0

    # Functions that replace those of `process`.

    def run(self, args):
        return self._execute(args)

    def run_to_end(self, args):
        return self._execute(args)

    def stream(self, args, on_line):
        result = self._execute(args, on_line)
        for line in result.stderr.splitlines():
            on_line(line)
        return result.exit_code

    def interactive(self, args):
        return self._execute(args, terminal=True).exit_code

    def launch(self, args):
        return self._execute(args).exit_code

    # Helpers to prepare and query the state.

    def add_image(self, tags=(), modes="light", built_at="2026-12-22T10:00:00+01:00", **changes):
        """An hdock image. With `labels`, those are used instead of hdock's."""
        labels = {
            "io.hdock.managed": "true",
            "io.hdock.modes": modes,
            "io.hdock.base-digest": DIGEST,
            "io.hdock.built-at": built_at,
        }
        image = {
            "Id": changes.get("id", self._new_id()),
            "Labels": changes.get("labels", labels),
            "Size": 404_000_000,
        }
        if tags:
            image["Names"] = ["localhost/" + tag for tag in tags]
        self.images.append(image)
        return "sha256:" + image["Id"]

    def add_container(self, name, labels=None, state="created", mounts=()):
        container = {
            "Id": self._new_id(),
            "Names": [name],
            "Labels": labels,
            "State": state,
            "Mounts": list(mounts),
            "Options": [],
        }
        self.containers.append(container)
        return container

    def container(self, engagement_id):
        for container in self.containers:
            if container["Names"] == ["hdock-" + engagement_id]:
                return container
        return None

    def commands(self):
        return [name for name, _, _ in self.calls]

    # Interpretation of the commands.

    def _execute(self, args, on_line=None, terminal=False):
        if args[0] != "podman":
            self.other_calls.append(args)
            if args[0] not in self.programs:
                pytest.fail("Unexpected program: {}".format(" ".join(args)))
            return self.programs[args[0]](args)

        name, options, values = self._parse(args[1:])
        self.calls.append((name, options, values))
        if name in self.before:
            self.before[name]()
        if name in self.failures:
            return self.failures[name]
        method = getattr(self, "_" + name.replace(" ", "_"))
        if name == "build":
            result = method(options, values, on_line)
        elif name == "exec":
            result = method(options, values, terminal)
        else:
            result = method(options, values)
        if name in self.interrupted:
            raise KeyboardInterrupt
        return result

    def _parse(self, args):
        name = args[0]
        rest = args[1:]
        if name not in _OPTIONS:
            name = " ".join(args[:2])
            rest = args[2:]
        if name not in _OPTIONS:
            pytest.fail("Unexpected Podman command: {}".format(" ".join(args)))
        with_value, flags = _OPTIONS[name]
        options = []
        while rest and rest[0].startswith("-"):
            option, separator, value = rest[0].partition("=")
            rest = rest[1:]
            if option in with_value:
                if not separator:
                    value = rest[0]
                    rest = rest[1:]
                options.append((option, value))
            elif option in flags and not separator:
                options.append((option, None))
            else:
                pytest.fail("Unexpected option in podman {}: {}".format(name, option))
        return name, options, rest

    def _new_id(self):
        self._ids += 1
        return "{:012x}".format(self._ids) + "f" * 52

    def _version(self, options, values):
        return Result(0, self.podman_version + "\n", "")

    def _info(self, options, values):
        return Result(0, str(self.storage) + "\n", "")

    def _system_migrate(self, options, values):
        return Result(0, "", "")

    def _pull(self, options, values):
        return Result(0, "", "")

    def _image_inspect(self, options, values):
        return Result(0, DIGEST + "\n", "")

    def _images(self, options, values):
        return Result(0, json.dumps(self.images), "")

    def _build(self, options, values, on_line):
        context = Path(values[0])
        self.build_context = {
            str(file.relative_to(context)): file.read_text(encoding="utf-8")
            for file in context.rglob("*")
            if file.is_file()
        }
        for line in self.build_lines:
            on_line(line)
        labels = dict(value.split("=", 1) for option, value in options if option == "--label")
        image_id = self.add_image(labels=labels)
        Path(dict(options)["--iidfile"]).write_text(image_id, encoding="utf-8")
        return Result(0, "", "")

    def _tag(self, options, values):
        image_id, name = values
        for image in self.images:
            if "sha256:" + image["Id"] == image_id:
                image.setdefault("Names", []).append(name)
                return Result(0, "", "")
        return Result(125, "", "Error: {}: image not known".format(image_id))

    def _create(self, options, values):
        single = dict(options)
        found = [image for image in self.images if "sha256:" + image["Id"] == values[0]]
        if not found:
            return Result(125, "", "Error: {}: image not known".format(values[0]))
        if any(single["--name"] in container["Names"] for container in self.containers):
            return Result(125, "", "Error: the container name is already in use")
        # The container inherits the labels of its image.
        labels = dict(found[0]["Labels"])
        labels.update(value.split("=", 1) for option, value in options if option == "--label")
        mounts = []
        for option, value in options:
            if option == "--mount":
                fields = dict(part.partition("=")[::2] for part in value.split(","))
                mounts.append({"Source": fields["source"], "Destination": fields["target"]})
        container = self.add_container(single["--name"], labels, "created", mounts)
        container["Options"] = options
        container["Image"] = values[0]
        Path(single["--cidfile"]).write_text(container["Id"], encoding="utf-8")
        return Result(0, container["Id"] + "\n", "")

    def _ps(self, options, values):
        found = self.containers
        if ("--all", None) not in options:
            found = [container for container in found if container["State"] == "running"]
        for option, value in options:
            if option == "--filter":
                label = value.removeprefix("label=")
                found = [item for item in found if label in (item["Labels"] or {})]
        return Result(0, json.dumps(found), "")

    def _by_id(self, container_id):
        for container in self.containers:
            if container["Id"] == container_id:
                return container
        pytest.fail("A container that does not exist is being used: {}".format(container_id))

    def _container_inspect(self, options, values):
        return Result(0, json.dumps([{"Mounts": self._by_id(values[0])["Mounts"]}]), "")

    def _start(self, options, values):
        self._by_id(values[0])["State"] = "running"
        return Result(0, "", "")

    def _stop(self, options, values):
        self._by_id(values[0])["State"] = "exited"
        return Result(0, "", "")

    def _rm(self, options, values):
        self.containers.remove(self._by_id(values[0]))
        return Result(0, "", "")

    def _exec(self, options, values, terminal):
        container = self._by_id(values[0])
        if container["State"] != "running":
            return Result(125, "", "Error: can only create exec sessions on running containers")
        if values[1:3] == ["infocmp", "--"]:
            return Result(int(values[3] not in KNOWN_TERMINALS), "", "")
        if values[1:] == ["zsh"] and terminal:
            environment = [value.split("=", 1) for option, value in options if option == "--env"]
            self.shell_environment = dict(environment)
            return Result(self.shell_exit_code, "", "")
        pytest.fail("Unexpected program in the container: {}".format(values[1:]))
