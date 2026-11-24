"""Read-only scheduling data for LLM features.

`SchedulingDataReader` pulls a unit's data through the existing services and
returns plain, pseudonymized dicts (no names, no staff ids). `SchedulingTools`
exposes the same reads as Claude tools. Every read is bound to one
already-authorized scope, so the model can never widen access through a tool
argument.
"""
import calendar
import json
import logging
from dataclasses import dataclass
from datetime import date
from typing import Any, Callable, Optional
from uuid import UUID

from anthropic.types.beta import BetaToolParam
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from app.models.models import ConstraintTypeScope
from app.repositories.on_call_shift_repository import MONTH_PATTERN, month_bounds
from app.services.constraint_service import ConstraintService
from app.services.constraint_type_service import ConstraintTypeService
from app.services.llm.pseudonymizer import Pseudonymizer
from app.services.on_call_settings_service import OnCallSettingsService
from app.services.on_call_shift_service import OnCallShiftService
from app.services.on_call_station_service import OnCallStationService
from app.services.special_date_service import SpecialDateService
from app.services.staff_service import StaffService

logger = logging.getLogger(__name__)

JsonDict = dict[str, Any]


@dataclass(frozen=True)
class SchedulingScope:
    unit_id: UUID
    division_id: UUID
    account_id: UUID


def validate_month(month: str) -> str:
    if not MONTH_PATTERN.match(month):
        raise ValueError("month must be in YYYY-MM format")
    return month


def month_calendar(month: str) -> list[JsonDict]:
    """Every date of the month with its weekday, so the model never has to
    do calendar arithmetic itself."""
    year, mon = (int(part) for part in month.split("-"))
    return [
        {"date": date(year, mon, day).isoformat(), "weekday": calendar.day_name[date(year, mon, day).weekday()]}
        for day in range(1, calendar.monthrange(year, mon)[1] + 1)
    ]


class SchedulingDataReader:
    def __init__(
        self,
        scope: SchedulingScope,
        staff_service: StaffService,
        on_call_shift_service: OnCallShiftService,
        constraint_service: ConstraintService,
        constraint_type_service: ConstraintTypeService,
        on_call_station_service: OnCallStationService,
        on_call_settings_service: OnCallSettingsService,
        special_date_service: SpecialDateService,
    ):
        self.scope = scope
        self._staff_service = staff_service
        self._on_call_shift_service = on_call_shift_service
        self._constraint_service = constraint_service
        self._constraint_type_service = constraint_type_service
        self._on_call_station_service = on_call_station_service
        self._on_call_settings_service = on_call_settings_service
        self._special_date_service = special_date_service
        self._members = list(staff_service.get_all_members(scope.unit_id))
        self.pseudonymizer = Pseudonymizer((member.id, member.name) for member in self._members)

    def _alias(self, staff_id: UUID) -> str:
        return self.pseudonymizer.alias(staff_id) or "unknown"

    def staff(self, month: Optional[str] = None) -> list[JsonDict]:
        result = []
        for member in self._members:
            entry: JsonDict = {
                "resident": self._alias(member.id),
                "active_since": member.active_since,
                "archived_since": member.archived_since,
            }
            if month is not None:
                certifications = (member.month_on_call_certifications or {}).get(month)
                entry["certified_station_ids"] = sorted(int(sid) for sid in certifications) if certifications else None
            result.append(entry)
        return result

    def certified_station_ids(self, staff_id: UUID, month: str) -> Optional[set[int]]:
        """None when the month has no certification data for this resident."""
        for member in self._members:
            if member.id == staff_id:
                certifications = (member.month_on_call_certifications or {}).get(month)
                return {int(sid) for sid in certifications} if certifications else None
        return None

    def on_call_month(self, month: str) -> JsonDict:
        monthly = self._on_call_shift_service.get_monthly(self.scope.unit_id, month)
        return {
            "is_published": monthly.is_published,
            "version": monthly.version,
            "days": [
                {
                    "date": shift.date.isoformat(),
                    "assignments": [
                        {"resident": self._alias(staff_id), "station_id": station_id}
                        for staff_id, station_id in shift.station_assignments.items()
                    ],
                }
                for shift in sorted(monthly.shifts, key=lambda s: s.date)
            ],
        }

    def constraints_month(self, month: str) -> JsonDict:
        monthly = self._constraint_service.get_monthly_constraints(self.scope.unit_id, month)
        entries = []
        for row in sorted(monthly["constraints"], key=lambda r: (r.date, r.type_id or 0)):
            entry: JsonDict = {
                "date": row.date.isoformat(),
                "constraint_type_id": row.type_id,
                "residents": [self._alias(staff_id) for staff_id in row.staff_member_ids],
            }
            if row.type_id is None:
                entry["friday_ranks"] = {
                    self._alias(UUID(staff_id)): rank for staff_id, rank in (row.staff_member_ranks or {}).items()
                }
            entries.append(entry)
        comments = [
            {
                "resident": self._alias(item.staff_member_id),
                "comments": [
                    {"date": c.date.isoformat() if c.date else None, "text": self.pseudonymizer.pseudonymize_text(c.comment)}
                    for c in item.comments
                ],
            }
            for item in monthly["user_comments"]
        ]
        return {"entries": entries, "resident_comments": comments}

    def blocked_dates_by_staff(self, month: str) -> dict[UUID, set[date]]:
        blocking_ids = {t["id"] for t in self.constraint_types() if t["kind"] == "blocking"}
        blocked: dict[UUID, set[date]] = {}
        for row in self._constraint_service.get_monthly_constraints(self.scope.unit_id, month)["constraints"]:
            if row.type_id in blocking_ids:
                for staff_id in row.staff_member_ids:
                    blocked.setdefault(staff_id, set()).add(row.date)
        return blocked

    def constraint_types(self) -> list[JsonDict]:
        return [
            {"id": t.id, "name": t.name, "kind": t.kind.value, "preference": t.preference}
            for t in self._constraint_type_service.get_all(self.scope.account_id, ConstraintTypeScope.SCHEDULE)
        ]

    def stations(self) -> list[JsonDict]:
        return [
            {
                "id": s.id,
                "name": s.name,
                "initials": s.initials,
                "number_of_residents": s.number_of_residents,
                "requires_independent": s.requires_independent,
                "distribution_mode": s.distribution_mode.value,
            }
            for s in self._on_call_station_service.get_all(self.scope.division_id)
        ]

    def unit_station_ids(self) -> set[int]:
        """The stations this unit covers; every active station when the
        unit has no restriction."""
        for settings in self._on_call_settings_service.get_unit_settings(self.scope.division_id):
            if settings.unit_id == self.scope.unit_id and settings.station_ids:
                return set(settings.station_ids)
        return {station["id"] for station in self.stations()}

    def special_dates(self, month: str) -> list[JsonDict]:
        start, end = month_bounds(month)
        types = self._special_date_service.get_types_for_unit(self.scope.unit_id, start, end)
        return [{"date": d.isoformat(), "type": t.value} for d, t in sorted(types.items())]


class _NoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _MonthInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    month: str

    @field_validator("month")
    @classmethod
    def _valid_month(cls, value: str) -> str:
        return validate_month(value)


_MONTH_SCHEMA: JsonDict = {
    "type": "object",
    "properties": {"month": {"type": "string", "description": "Month in YYYY-MM format, e.g. 2026-12"}},
    "required": ["month"],
    "additionalProperties": False,
}
_NO_INPUT_SCHEMA: JsonDict = {"type": "object", "properties": {}, "additionalProperties": False}


@dataclass(frozen=True)
class _ToolSpec:
    name: str
    description: str
    schema: JsonDict
    input_model: type[BaseModel]
    run: Callable[[SchedulingDataReader, Any], Any]


_TOOL_SPECS: tuple[_ToolSpec, ...] = (
    _ToolSpec(
        "get_staff",
        "List the unit's residents by alias (R1, R2, ...) with their active/archived months and, for the given "
        "month, the on-call station ids they are certified for (null means no certification data).",
        _MONTH_SCHEMA, _MonthInput, lambda reader, args: reader.staff(args.month),
    ),
    _ToolSpec(
        "get_on_call_month",
        "The unit's on-call roster for a month: per date, which resident covers which station id, plus whether "
        "the month is published.",
        _MONTH_SCHEMA, _MonthInput, lambda reader, args: reader.on_call_month(args.month),
    ),
    _ToolSpec(
        "get_constraints_month",
        "The unit's constraints calendar for a month: per date and constraint type id, the residents it applies "
        "to; Friday-rank rows (constraint_type_id null) carry ranks. Also the residents' free-text comments.",
        _MONTH_SCHEMA, _MonthInput, lambda reader, args: reader.constraints_month(args.month),
    ),
    _ToolSpec(
        "get_constraint_types",
        "The account's constraint types: id, name, kind (blocking = resident cannot be on call; preference = a "
        "wish, preference 1 want / 0 informational / -1 prefer not).",
        _NO_INPUT_SCHEMA, _NoInput, lambda reader, args: reader.constraint_types(),
    ),
    _ToolSpec(
        "get_stations",
        "The division's active on-call stations: id, name, initials, residents needed per shift, distribution mode.",
        _NO_INPUT_SCHEMA, _NoInput, lambda reader, args: reader.stations(),
    ),
    _ToolSpec(
        "get_calendar",
        "Every date of a month with its weekday, plus the month's special dates (holidays: partial_day, "
        "sabbatical, regular).",
        _MONTH_SCHEMA, _MonthInput,
        lambda reader, args: {"days": month_calendar(args.month), "special_dates": reader.special_dates(args.month)},
    ),
)


class SchedulingTools:
    """Claude tool definitions and execution over one scoped reader."""

    def __init__(self, reader: SchedulingDataReader):
        self.reader = reader
        self._specs = {spec.name: spec for spec in _TOOL_SPECS}

    @staticmethod
    def definitions() -> list[BetaToolParam]:
        # Fixed order keeps the tools prefix byte-identical, so it caches.
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "input_schema": spec.schema,
                "strict": True,
                "eager_input_streaming": True,
            }
            for spec in _TOOL_SPECS
        ]

    def execute(self, name: str, raw_input: Any) -> tuple[str, bool]:
        """Runs one tool call. Returns (content, is_error)."""
        spec = self._specs.get(name)
        if spec is None:
            return f"Unknown tool: {name}", True
        try:
            args = spec.input_model.model_validate(raw_input if isinstance(raw_input, dict) else {})
        except ValidationError as e:
            return f"Invalid input: {e.errors(include_url=False)}", True
        try:
            result = spec.run(self.reader, args)
        except ValueError as e:
            return f"Error: {e}", True
        logger.info("Executed LLM tool %s (unit_id=%s)", name, self.reader.scope.unit_id)
        return json.dumps(result, ensure_ascii=False, default=str), False
