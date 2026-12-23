import uuid
from typing import Annotated

from pydantic import Field, StringConstraints

from receptionist.core.db import E164_PATTERN
from receptionist.core.schemas import RequestModel, ResponseModel

E164Phone = Annotated[str, StringConstraints(pattern=E164_PATTERN)]


class CustomerInput(RequestModel):
    phone: E164Phone
    name: str | None = Field(default=None, min_length=1, max_length=200)


class CustomerRead(ResponseModel):
    id: uuid.UUID
    phone_e164: str
    name: str | None
