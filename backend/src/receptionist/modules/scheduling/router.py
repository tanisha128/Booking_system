import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response, status
from pydantic import AwareDatetime

from receptionist.core.deps import OWNER_OR_MANAGER, STAFF_ONLY, PrincipalDep, TenantSessionDep
from receptionist.modules.scheduling.models import (
    BookingSource,
    BookingStatus,
    ChangeRequestStatus,
)
from receptionist.modules.scheduling.schemas import (
    AvailabilityRead,
    BookingCreate,
    BookingListItem,
    BookingRead,
    BookingReschedule,
    ChangeRequestCreate,
    ChangeRequestDecision,
    ChangeRequestListItem,
    ChangeRequestRead,
    TimeOffCreate,
    TimeOffRead,
    WeeklyHoursRead,
    WeeklyHoursUpdate,
)
from receptionist.modules.scheduling.service import SchedulingService

router = APIRouter(tags=["scheduling"])


def _scheduling_service(session: TenantSessionDep, principal: PrincipalDep) -> SchedulingService:
    return SchedulingService(session, principal.tenant_id)


SchedulingServiceDep = Annotated[SchedulingService, Depends(_scheduling_service)]
IdempotencyKeyHeader = Annotated[
    str | None, Header(alias="Idempotency-Key", min_length=1, max_length=255)
]


@router.get("/hours/{staff_id}")
async def get_hours(
    staff_id: uuid.UUID, scheduling: SchedulingServiceDep, principal: PrincipalDep
) -> WeeklyHoursRead:
    principal.ensure_can_view_staff(staff_id)
    return await scheduling.get_hours(staff_id)


@router.put("/hours/{staff_id}", dependencies=[OWNER_OR_MANAGER])
async def replace_hours(
    staff_id: uuid.UUID, request: WeeklyHoursUpdate, scheduling: SchedulingServiceDep
) -> WeeklyHoursRead:
    return await scheduling.replace_hours(staff_id, request.shifts)


@router.get("/hours/{staff_id}/time-off")
async def list_time_off(
    staff_id: uuid.UUID, scheduling: SchedulingServiceDep, principal: PrincipalDep
) -> list[TimeOffRead]:
    principal.ensure_can_view_staff(staff_id)
    return await scheduling.list_time_off(staff_id)


@router.post(
    "/hours/{staff_id}/time-off",
    status_code=status.HTTP_201_CREATED,
    dependencies=[OWNER_OR_MANAGER],
)
async def add_time_off(
    staff_id: uuid.UUID, request: TimeOffCreate, scheduling: SchedulingServiceDep
) -> TimeOffRead:
    return await scheduling.add_time_off(staff_id, request)


@router.delete("/hours/{staff_id}/time-off/{time_off_id}", dependencies=[OWNER_OR_MANAGER])
async def remove_time_off(
    staff_id: uuid.UUID, time_off_id: uuid.UUID, scheduling: SchedulingServiceDep
) -> Response:
    await scheduling.remove_time_off(staff_id, time_off_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/time-off")
async def time_off_between(
    scheduling: SchedulingServiceDep,
    principal: PrincipalDep,
    start: AwareDatetime,
    end: AwareDatetime,
    staff_id: uuid.UUID | None = None,
) -> list[TimeOffRead]:
    """Everyone's time off touching [start, end); staff see only their own."""
    return await scheduling.time_off_between(start, end, staff_id=principal.visible_staff(staff_id))


@router.get("/availability")
async def availability(
    scheduling: SchedulingServiceDep,
    principal: PrincipalDep,
    service_id: uuid.UUID,
    day: Annotated[date, Query(description="First day, in the tenant's local calendar.")],
    days: Annotated[int, Query(ge=1, le=14)] = 1,
    staff_id: uuid.UUID | None = None,
) -> AvailabilityRead:
    return await scheduling.availability(service_id, day, days, principal.visible_staff(staff_id))


@router.get("/bookings")
async def list_bookings(
    scheduling: SchedulingServiceDep,
    principal: PrincipalDep,
    start: AwareDatetime,
    end: AwareDatetime,
    staff_id: uuid.UUID | None = None,
    booking_status: Annotated[BookingStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> list[BookingListItem]:
    bookings = await scheduling.list_bookings(
        start,
        end,
        staff_id=principal.visible_staff(staff_id),
        status=booking_status,
        limit=limit,
    )
    return await scheduling.with_customers(bookings)


@router.post("/bookings", status_code=status.HTTP_201_CREATED, dependencies=[OWNER_OR_MANAGER])
async def create_booking(
    request: BookingCreate,
    scheduling: SchedulingServiceDep,
    idempotency_key: IdempotencyKeyHeader = None,
) -> BookingRead:
    return await scheduling.create_booking(
        request, source=BookingSource.DASHBOARD, idempotency_key=idempotency_key
    )


@router.post("/bookings/{booking_id}/reschedule", dependencies=[OWNER_OR_MANAGER])
async def reschedule_booking(
    booking_id: uuid.UUID,
    request: BookingReschedule,
    scheduling: SchedulingServiceDep,
    idempotency_key: IdempotencyKeyHeader = None,
) -> BookingRead:
    return await scheduling.reschedule_booking(booking_id, request, idempotency_key=idempotency_key)


@router.post("/bookings/{booking_id}/cancel", dependencies=[OWNER_OR_MANAGER])
async def cancel_booking(
    booking_id: uuid.UUID,
    scheduling: SchedulingServiceDep,
    idempotency_key: IdempotencyKeyHeader = None,
) -> BookingRead:
    return await scheduling.cancel_booking(booking_id, idempotency_key=idempotency_key)


@router.post(
    "/bookings/{booking_id}/change-requests",
    status_code=status.HTTP_201_CREATED,
    dependencies=[STAFF_ONLY],
)
async def request_booking_change(
    booking_id: uuid.UUID,
    request: ChangeRequestCreate,
    scheduling: SchedulingServiceDep,
    principal: PrincipalDep,
) -> ChangeRequestRead:
    """Staff cannot change a booking directly: they ask, and an owner or manager decides."""
    assert principal.staff_id is not None  # noqa: S101  # guaranteed for role=staff
    return await scheduling.request_change(
        booking_id, request, requested_by=principal.user_id, staff_id=principal.staff_id
    )


@router.get("/booking-change-requests")
async def list_change_requests(
    scheduling: SchedulingServiceDep,
    principal: PrincipalDep,
    request_status: Annotated[ChangeRequestStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> list[ChangeRequestListItem]:
    """Owners and managers see the whole queue; a staff member sees only their own requests."""
    requests = await scheduling.list_change_requests(
        status=request_status,
        requested_by=principal.user_id if principal.own_staff_only else None,
        limit=limit,
    )
    return await scheduling.with_bookings(requests)


@router.post("/booking-change-requests/{request_id}/approve", dependencies=[OWNER_OR_MANAGER])
async def approve_change_request(
    request_id: uuid.UUID,
    decision: ChangeRequestDecision,
    scheduling: SchedulingServiceDep,
    principal: PrincipalDep,
) -> ChangeRequestRead:
    return await scheduling.approve_change(
        request_id, decided_by=principal.user_id, note=decision.note
    )


@router.post("/booking-change-requests/{request_id}/reject", dependencies=[OWNER_OR_MANAGER])
async def reject_change_request(
    request_id: uuid.UUID,
    decision: ChangeRequestDecision,
    scheduling: SchedulingServiceDep,
    principal: PrincipalDep,
) -> ChangeRequestRead:
    return await scheduling.reject_change(
        request_id, decided_by=principal.user_id, note=decision.note
    )
