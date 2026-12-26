"""Containerized environments for security engagements."""


def version() -> str:
    """The one of the installed package."""
    # Here, because it is slow to load and few commands need it.
    from importlib import metadata

    return metadata.version("hdock")
