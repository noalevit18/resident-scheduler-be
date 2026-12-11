"""In-memory fakes for the AI feature tests. No database, no network."""
from contextlib import contextmanager
from datetime import date
from types import SimpleNamespace
from typing import Any, Iterator, Optional
from uuid import UUID, uuid4

from app.models.models import ConstraintTypeKind, OnCallDistributionMode
from app.schemas.schemas import OnCallUnitSettingsResponse
from app.services.constraint_service import ConstraintService
from app.services.llm.tools import SchedulingDataReader, SchedulingScope
from app.services.on_call_shift_service import OnCallShiftService

UNIT_ID = UUID("00000000-0000-0000-0000-0000000000a1")
DIVISION_ID = UUID("00000000-0000-0000-0000-0000000000d1")
ACCOUNT_ID = UUID("00000000-0000-0000-0000-0000000000c1")
DANA = UUID("00000000-0000-0000-0000-000000000001")
YOSSI = UUID("00000000-0000-0000-0000-000000000002")
NOA = UUID("00000000-0000-0000-0000-000000000003")
BLOCKING_TYPE_ID = 10
PREFERENCE_TYPE_ID = 11
ER_STATION_ID = 100
ICU_STATION_ID = 200


def member(staff_id: UUID, name: str, certifications: Optional[dict[str, dict[str, int]]] = None) -> SimpleNamespace:
    return SimpleNamespace(
        id=staff_id, name=name, active_since=None, archived_since=None,
        month_on_call_certifications=certifications or {},
    )


class FakeStaffService:
    def __init__(self, members: list[SimpleNamespace]):
        self.members = members

    def get_all_members(self, unit_id: UUID) -> list[SimpleNamespace]:
        return self.members

    def get_unit_member_ids(self, ids: list[UUID], unit_id: UUID) -> set[UUID]:
        return set(ids) & {m.id for m in self.members}


class FakeConstraintTypeService:
    def __init__(self) -> None:
        self.types = [
            SimpleNamespace(id=BLOCKING_TYPE_ID, name="Vacation", kind=ConstraintTypeKind.BLOCKING, preference=0),
            SimpleNamespace(id=PREFERENCE_TYPE_ID, name="Wants on-call", kind=ConstraintTypeKind.PREFERENCE, preference=1),
        ]

    def get_all(self, account_id: UUID) -> list[SimpleNamespace]:
        return self.types

    def get_existing_ids(self, ids: list[int], account_id: UUID) -> set[int]:
        return set(ids) & {t.id for t in self.types}


class FakeConstraintRepository:
    def __init__(self, rows: list[SimpleNamespace]):
        self.rows = rows

    def get_by_month(self, unit_id: UUID, month: str) -> list[SimpleNamespace]:
        return self.rows


class FakeSubmissionRepository:
    def get_by_unit_month(self, unit_id: UUID, month: str) -> list[SimpleNamespace]:
        return []


class FakeOnCallStationService:
    def __init__(self) -> None:
        self.stations = [
            SimpleNamespace(id=ER_STATION_ID, name="ER", initials="ER", number_of_residents=1, requires_independent=False,
                            distribution_mode=OnCallDistributionMode.ROTATION_DAILY),
            SimpleNamespace(id=ICU_STATION_ID, name="ICU", initials="IC", number_of_residents=1, requires_independent=True,
                            distribution_mode=OnCallDistributionMode.ROTATION_DAILY),
        ]

    def get_all(self, division_id: UUID, include_deleted: bool = False) -> list[SimpleNamespace]:
        return self.stations

    def get_by_ids(self, ids: list[int], division_id: UUID, include_deleted: bool = True) -> dict[int, SimpleNamespace]:
        return {s.id: s for s in self.stations if s.id in ids}


class FakeOnCallSettingsService:
    def __init__(self, covered_station_ids: list[int]):
        self.covered_station_ids = covered_station_ids

    def get_unit_settings(self, division_id: UUID) -> list[OnCallUnitSettingsResponse]:
        return [OnCallUnitSettingsResponse(unit_id=UNIT_ID, station_ids=self.covered_station_ids)]


class FakeSpecialDateService:
    def get_types_for_unit(self, unit_id: UUID, start: date, end: date) -> dict:
        return {}


class FakeOnCallShiftReadService:
    def get_monthly(self, unit_id: UUID, month: str, version: Optional[int] = None) -> SimpleNamespace:
        return SimpleNamespace(is_published=False, version=0, shifts=[])


def constraint_row(type_id: Optional[int], day: date, staff_ids: list[UUID]) -> SimpleNamespace:
    return SimpleNamespace(type_id=type_id, date=day, staff_member_ids=staff_ids, staff_member_ranks={})


def build_reader(
    members: Optional[list[SimpleNamespace]] = None,
    constraint_rows: Optional[list[SimpleNamespace]] = None,
    covered_station_ids: Optional[list[int]] = None,
) -> tuple[SchedulingDataReader, ConstraintService, OnCallShiftService]:
    staff_service = FakeStaffService(members if members is not None else [
        member(DANA, "Dana Cohen"), member(YOSSI, "Yossi Levi"), member(NOA, "נועה ברק"),
    ])
    constraint_type_service = FakeConstraintTypeService()
    station_service = FakeOnCallStationService()
    # Real services with fake collaborators: their validation logic is under
    # test. The fake repositories have no save methods, so a save would fail.
    constraint_service = ConstraintService(
        FakeConstraintRepository(constraint_rows or []), FakeSubmissionRepository(), None,  # type: ignore[arg-type]
        constraint_type_service, staff_service,  # type: ignore[arg-type]
    )
    on_call_shift_service = OnCallShiftService(None, station_service, staff_service, None, None)  # type: ignore[arg-type]
    reader = SchedulingDataReader(
        SchedulingScope(unit_id=UNIT_ID, division_id=DIVISION_ID, account_id=ACCOUNT_ID),
        staff_service,  # type: ignore[arg-type]
        FakeOnCallShiftReadService(),  # type: ignore[arg-type]
        constraint_service,
        constraint_type_service,  # type: ignore[arg-type]
        station_service,  # type: ignore[arg-type]
        FakeOnCallSettingsService(covered_station_ids or []),  # type: ignore[arg-type]
        FakeSpecialDateService(),  # type: ignore[arg-type]
    )
    return reader, constraint_service, on_call_shift_service


class FakeTurn:
    def __init__(self, texts: list[str], content: list[Any], stop_reason: str):
        self._texts = texts
        self._message = SimpleNamespace(content=content, stop_reason=stop_reason)

    @property
    def text_stream(self) -> Iterator[str]:
        return iter(self._texts)

    def final_message(self) -> SimpleNamespace:
        return self._message


class FakeLlm:
    """Returns canned outputs and records every request it receives."""

    def __init__(
        self,
        parse_output: Any = None,
        turns: Optional[list[FakeTurn]] = None,
        error: Optional[Exception] = None,
        structured_turns: Optional[list[SimpleNamespace]] = None,
    ):
        self.parse_output = parse_output
        self.turns = list(turns or [])
        self.structured_turns = list(structured_turns or [])
        self.error = error
        self.requests: list[dict[str, Any]] = []

    def parse(self, **kwargs: Any) -> Any:
        self.requests.append(kwargs)
        if self.error:
            raise self.error
        return self.parse_output

    def structured_turn(self, **kwargs: Any) -> SimpleNamespace:
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        if self.error:
            raise self.error
        return self.structured_turns.pop(0)

    @contextmanager
    def stream_turn(self, **kwargs: Any) -> Iterator[FakeTurn]:
        # Snapshot: the service keeps appending to the same list.
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        if self.error:
            raise self.error
        yield self.turns.pop(0)


def tool_use(name: str, tool_input: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", id=f"toolu_{uuid4().hex[:8]}", name=name, input=tool_input)


def text_block(text: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=text)
