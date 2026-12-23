import uuid

from pydantic import Field

from receptionist.core.schemas import RequestModel, ResponseModel


class StaffCreate(RequestModel):
    display_name: str = Field(min_length=1, max_length=200)


class StaffUpdate(RequestModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    is_active: bool | None = None


class StaffServicesUpdate(RequestModel):
    service_ids: list[uuid.UUID]


class StaffRead(ResponseModel):
    id: uuid.UUID
    display_name: str
    is_active: bool
    service_ids: list[uuid.UUID]


class ServiceCreate(RequestModel):
    name: str = Field(min_length=1, max_length=200)
    duration_minutes: int = Field(ge=1, le=720)


class ServiceUpdate(RequestModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    duration_minutes: int | None = Field(default=None, ge=1, le=720)
    is_active: bool | None = None


class ServiceRead(ResponseModel):
    id: uuid.UUID
    name: str
    duration_minutes: int
    is_active: bool
