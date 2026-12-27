"""Errors shown to the user. `exit_code` is the exit code of the CLI."""


class HdockError(Exception):
    """The operation failed."""

    exit_code = 1


class UsageError(HdockError):
    """Incorrect use: an invalid id, a mode that does not exist..."""

    exit_code = 2


class HostError(HdockError):
    """The host is not ready."""

    exit_code = 3


class PodmanError(HdockError):
    """Podman failed, or gave an answer that cannot be understood."""


class JournalError(HdockError):
    """The management log could not be written."""


def unexpected(error: Exception) -> HdockError:
    """For what nobody foresaw, so that it is shown like the others."""
    return HdockError("Unexpected error: {!r}".format(error))
