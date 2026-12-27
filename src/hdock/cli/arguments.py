"""The arguments that several commands take."""

from typing import Annotated

import typer

EngagementId = Annotated[str, typer.Argument(metavar="ID", help="Engagement identifier.")]
