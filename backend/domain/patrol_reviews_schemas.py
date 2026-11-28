from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints

Ticket = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class RecomputeReviews(BaseModel):
    model_config = ConfigDict(extra='forbid')
    flag: Ticket | None = None
    token: Ticket | None = None


class ClaimTicket(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ticket: Ticket
