import logging
from collections import defaultdict
from datetime import date, timedelta
from typing import Optional
from uuid import UUID

from app.context import get_current_user_label
from app.models.models import SpecialDateType, StationAssigneeType, StationVersion
from app.repositories.on_call_generation_repository import (
    GenerationStaffMember,
    GenerationUnit,
    OnCallGenerationRepository,
)
from app.repositories.on_call_shift_repository import OnCallShiftRepository, month_bounds
from app.repositories.special_date_repository import SpecialDateRepository
from app.repositories.staff_repository import rotation_ids_in_effect
from app.repositories.station_repository import StationRepository, version_in_effect
from app.schemas.schemas import (
    OnCallDailyStaffingResponse,
    OnCallGenerationRequest,
    OnCallGenerationResident,
    OnCallGenerationResponse,
    OnCallGenerationShift,
    OnCallGenerationStatus,
    OnCallIdleResident,
    OnCallReplacementLoad,
    OnCallReplacementOption,
    OnCallReplacementRequest,
    OnCallReplacementResponse,
    OnCallShiftCountMiss,
    OnCallUnhonoredWant,
    OnCallResidentDay,
    OnCallStaffingShortage,
    OnCallUnfilledSlot,
    OnCallUnitDailyStaffing,
)
from app.services.on_call_replacement_solver import ReplacementInput, ReplacementOption, find_replacements
from app.services.on_call_settings_service import OnCallSettingsService
from app.services.on_call_solver import (
    OnCallSolverError,
    ProposedShift,
    ResidentDay,
    Shortage,
    SolverInput,
    SolverResident,
    SolverSlot,
    StaffingRule,
    solve,
    solver_workers,
    weekend_days,
)
from app.services.schedule_station_sync import FRIDAY, SATURDAY, is_version_active_on_date, js_day_of_week

logger = logging.getLogger(__name__)

# Rotation names that mean the department itself (the FE's BASE_ROTATION and its English alias).
DEPARTMENT_ROTATION_NAMES = frozenset({"מחלקה", "Ward"})

# The previous month's days that still affect this month: back-to-back shifts and sandwiches across the boundary.
PREVIOUS_DAYS_CONSIDERED = 2


class OnCallGenerationError(Exception):
    """A generation request that can't be run (400)."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


def month_days(month: str) -> list[date]:
    start, end = month_bounds(month)
    return [start + timedelta(days=offset) for offset in range((end - start).days)]


def previous_month(month: str) -> str:
    start, _ = month_bounds(month)
    return (start - timedelta(days=1)).strftime("%Y-%m")


def is_in_department(rotation_ids: list[int], rotation_names: dict[int, str]) -> bool:
    """Whether a resident on these rotations works in their unit's daily schedule, as the FE reads it: no rotation, a
    rotation named for the department, or one since deleted (its first rotation decides)."""
    if not rotation_ids:
        return True
    name = rotation_names.get(rotation_ids[0])
    return name is None or name in DEPARTMENT_ROTATION_NAMES


def is_active_in_month(member: GenerationStaffMember, month: str) -> bool:
    """Joined by `month` and not archived before or in it ("YYYY-MM" values, as the FE compares them)."""
    if member.active_since and month < member.active_since[:7]:
        return False
    return not (member.archived_since and month >= member.archived_since[:7])


def daily_minimum(version: StationVersion, day: date, special_types: dict[date, SpecialDateType]) -> int:
    """The station's minimum that day: Fridays and holiday eves use the half-day one, Saturdays and holidays the
    sabbatical one (the FE's minStaffOn)."""
    regular = version.min_staff_members if version.min_staff_members is not None else 1
    half_day = version.min_staff_on_half_day if version.min_staff_on_half_day is not None else regular
    sabbatical = version.min_staff_on_sabbatical if version.min_staff_on_sabbatical is not None else regular
    dow = js_day_of_week(day)
    if dow == FRIDAY:
        return half_day
    if dow == SATURDAY:
        return sabbatical
    special = special_types.get(day)
    if special == SpecialDateType.SABBATICAL:
        return sabbatical
    if special == SpecialDateType.PARTIAL_DAY:
        return half_day
    return regular


def mandatory_resident_stations(
    versions_by_station: dict[int, list[StationVersion]], day: date, special_types: dict[date, SpecialDateType],
) -> dict[int, StationVersion]:
    """The stations that need residents that day, by id: those counted in the unit's minimum. A station pulled
    from other units needs none of the unit's own."""
    stations: dict[int, StationVersion] = {}
    for station_id, versions in versions_by_station.items():
        version = version_in_effect(versions, day)
        if (
            version and version.assignee_type == StationAssigneeType.RESIDENT
            and not version.optional and not version.is_secondary and not version.pull_from_units
            and is_version_active_on_date(version, day, special_types)
        ):
            stations[station_id] = version
    return stations


def required_daily_staff(
    versions_by_station: dict[int, list[StationVersion]], days: list[date], special_types: dict[date, SpecialDateType],
) -> dict[date, int]:
    """The residents a unit's mandatory stations need each day, by their configuration."""
    required: dict[date, int] = {}
    for day in days:
        stations = mandatory_resident_stations(versions_by_station, day, special_types)
        total = sum(daily_minimum(version, day, special_types) for version in stations.values())
        if total > 0:
            required[day] = total
    return required


def is_rotational_minimum_day(day: date, special_types: dict[date, SpecialDateType]) -> bool:
    """A nurtured unit's minimum applies on weekdays only: not on a Friday, a Saturday, a holiday eve or a holiday."""
    return js_day_of_week(day) not in (FRIDAY, SATURDAY) and special_types.get(day) not in (
        SpecialDateType.SABBATICAL, SpecialDateType.PARTIAL_DAY,
    )


def _resident_day(entry: ResidentDay) -> OnCallResidentDay:
    return OnCallResidentDay(resident_id=entry.resident_id, unit_id=entry.unit_id, date=entry.date)


def _shortage(entry: Shortage) -> OnCallStaffingShortage:
    return OnCallStaffingShortage(unit_id=entry.unit_id, date=entry.date, available=entry.available, required=entry.required)


def _shift(shift: ProposedShift) -> OnCallGenerationShift:
    return OnCallGenerationShift(
        resident_id=shift.resident_id, unit_id=shift.unit_id, date=shift.date, station_id=shift.station_id,
    )


def _replacement_option(option: ReplacementOption, left: list[ProposedShift]) -> OnCallReplacementOption:
    return OnCallReplacementOption(
        assigned=[_shift(shift) for shift in option.assigned],
        unassigned=[_shift(shift) for shift in [*left, *option.unassigned]],
        loads=[
            OnCallReplacementLoad(
                resident_id=load.resident_id,
                unit_id=load.unit_id,
                shifts_before=load.shifts_before,
                shifts_after=load.shifts_after,
                weekend_shifts_before=load.weekend_shifts_before,
                weekend_shifts_after=load.weekend_shifts_after,
            )
            for load in option.loads
        ],
        prefer_not_shifts=[_resident_day(entry) for entry in option.prefer_not_shifts],
        lost_wants=[_resident_day(entry) for entry in option.lost_wants],
        sandwich_days=[_resident_day(entry) for entry in option.sandwich_days],
    )


class OnCallGenerationService:
    def __init__(
        self,
        repository: OnCallGenerationRepository,
        settings_service: OnCallSettingsService,
        shift_repository: OnCallShiftRepository,
        station_repository: StationRepository,
        special_date_repository: SpecialDateRepository,
    ):
        self.repository = repository
        self.settings_service = settings_service
        self.shift_repository = shift_repository
        self.station_repository = station_repository
        self.special_date_repository = special_date_repository

    # --- Daily staffing ---

    def get_daily_staffing(self, division_id: UUID, month: str) -> OnCallDailyStaffingResponse:
        """What every residents unit's daily schedule needs of its residents each day of the month: its resident stations'
        minimums only. A nurtured unit's rotational minimum is the generator's goal, not a need the roster is checked for."""
        units = self.repository.residents_units(division_id)
        days = month_days(month)
        special_types = self._special_types(units, days[0], days[-1])
        rules = [
            rule for rule in self._staffing_rules(division_id, month, units, days, special_types) if not rule.is_nurtured
        ]
        logger.info("Computed on-call daily staffing of %d units (division_id=%s, month=%s)", len(rules), division_id, month)
        return OnCallDailyStaffingResponse(
            shift_length_hours=self.settings_service.get_general_settings(division_id).shift_length_hours,
            weekend_dates=sorted(weekend_days(days, special_types)),
            units=[
                OnCallUnitDailyStaffing(
                    unit_id=rule.unit_id,
                    resident_ids=sorted(rule.resident_ids, key=str),
                    required_by_date=rule.required_by_date,
                    absent_by_date={day: sorted(ids, key=str) for day, ids in rule.absent_by_date.items()},
                    linked_on_call_station_ids_by_date={
                        day: sorted(ids) for day, ids in rule.linked_station_ids_by_date.items()
                    },
                )
                for rule in rules
            ],
        )

    def _special_types(self, units: list[GenerationUnit], start: date, end: date) -> dict[date, SpecialDateType]:
        """Special dates belong to the account, so any of the division's units finds them."""
        if not units:
            return {}
        return self.special_date_repository.get_types_for_unit(units[0].id, start, end + timedelta(days=1))

    def _staffing_rules(
        self, division_id: UUID, month: str, units: list[GenerationUnit], days: list[date],
        special_types: dict[date, SpecialDateType],
    ) -> list[StaffingRule]:
        """Every unit: the residents working in it this month and its stations' daily need — a regular unit's own
        residents (not rotating out), a nurtured unit's residents rotating into it and its own — and, on weekend days, the
        on-call stations linked to those stations. A nurtured unit with a rotational minimum also has that one: of the
        residents rotating into it, on the days it applies (never a weekend day)."""
        nurtured_by_rotation = self.repository.nurtured_unit_by_rotation(division_id)
        rotation_names = self.repository.rotation_names(division_id)
        # A rotating resident's constraints may sit in their home unit's calendar or the nurtured one's: any unit's.
        blocked = self.repository.blocked_days([unit.id for unit in units], month)
        home: dict[UUID, set[UUID]] = defaultdict(set)
        rotating_in: dict[UUID, set[UUID]] = defaultdict(set)
        for member in self.repository.staff_members([unit.id for unit in units]):
            if not is_active_in_month(member, month):
                continue
            rotation_ids = rotation_ids_in_effect(member.month_rotation, month)
            if is_in_department(rotation_ids, rotation_names):
                home[member.unit_id].add(member.id)
            for rotation_id in rotation_ids:
                nurtured_unit_id = nurtured_by_rotation.get(rotation_id)
                if nurtured_unit_id is not None:
                    rotating_in[nurtured_unit_id].add(member.id)

        versions_by_unit = {unit.id: self.station_repository.get_unit_versions(unit.id) for unit in units}
        on_call_station_ids = self.station_repository.get_on_call_station_ids(
            [station_id for versions in versions_by_unit.values() for station_id in versions]
        )

        def linked_station_ids(unit_id: UUID) -> dict[date, frozenset[int]]:
            linked = {
                day: frozenset(
                    on_call_station_id
                    for station_id in mandatory_resident_stations(versions_by_unit[unit_id], day, special_types)
                    for on_call_station_id in on_call_station_ids.get(station_id, [])
                )
                for day in weekend_days(days, special_types)
            }
            return {day: ids for day, ids in sorted(linked.items()) if ids}

        def rule(
            unit_id: UUID, is_nurtured: bool, resident_ids: set[UUID], required: dict[date, int],
            linked: Optional[dict[date, frozenset[int]]] = None,
        ) -> StaffingRule:
            absent = {
                day: frozenset(blocked.get(day, set()) & resident_ids)
                for day in required if blocked.get(day, set()) & resident_ids
            }
            return StaffingRule(unit_id, is_nurtured, frozenset(resident_ids), required, absent, linked or {})

        rules = []
        for unit in units:
            working = home[unit.id] | rotating_in[unit.id] if unit.is_nurtured else home[unit.id]
            required = required_daily_staff(versions_by_unit[unit.id], days, special_types)
            if required:
                rules.append(rule(unit.id, False, working, required, linked_station_ids(unit.id)))
            minimum = (unit.min_rotational_residents or 0) if unit.is_nurtured else 0
            if minimum > 0:
                rotational = {day: minimum for day in days if is_rotational_minimum_day(day, special_types)}
                rules.append(rule(unit.id, True, rotating_in[unit.id], rotational))
        return rules

    def _rotation_groups(self, division_id: UUID, month: str, units: list[GenerationUnit]) -> list[frozenset[UUID]]:
        """The residents on each rotation this month: each unit's in its department, and each other rotation's (from
        whichever unit)."""
        rotation_names = self.repository.rotation_names(division_id)
        groups: dict[tuple[str, object], set[UUID]] = defaultdict(set)
        for member in self.repository.staff_members([unit.id for unit in units]):
            if not is_active_in_month(member, month):
                continue
            rotation_ids = rotation_ids_in_effect(member.month_rotation, month)
            if is_in_department(rotation_ids, rotation_names):
                groups[("department", member.unit_id)].add(member.id)
            else:
                for rotation_id in rotation_ids:
                    groups[("rotation", rotation_id)].add(member.id)
        return [frozenset(groups[key]) for key in sorted(groups, key=str)]

    def _previous_month_load(
        self, units: list[GenerationUnit], month: str, special_types: dict[date, SpecialDateType],
    ) -> tuple[dict[UUID, set[date]], dict[UUID, int]]:
        """Per resident, the previous month's last on-call days (those that still affect this one) and how many of its
        weekend days they were on call."""
        previous = previous_month(month)
        previous_days = month_days(previous)
        previous_weekends = weekend_days(previous_days, special_types)
        on_call_days: dict[UUID, set[date]] = defaultdict(set)
        weekend_shifts: dict[UUID, int] = defaultdict(int)
        for unit in units:
            for row in self.shift_repository.get_by_month(unit.id, previous):
                for resident_id in (row.station_assignments or {}):
                    if row.date >= previous_days[-PREVIOUS_DAYS_CONSIDERED]:
                        on_call_days[UUID(resident_id)].add(row.date)
                    if row.date in previous_weekends:
                        weekend_shifts[UUID(resident_id)] += 1
        return on_call_days, weekend_shifts

    def _residents_only(self, sent: list[OnCallGenerationResident]) -> list[OnCallGenerationResident]:
        """Without any other staff the page may have sent: only residents and external physicians are given shifts."""
        others = self.repository.non_resident_ids([resident.id for resident in sent if not resident.is_external])
        return [resident for resident in sent if resident.id not in others]

    # --- Generation ---

    def generate(self, division_id: UUID, month: str, data: OnCallGenerationRequest) -> OnCallGenerationResponse:
        """Fills the empty slots of `data.unit_ids` around the page's current shifts. Nothing is saved: the page
        applies the proposal to its draft."""
        units = self.repository.residents_units(division_id)
        days = month_days(month)
        self._validate(units, days, data)
        special_types = self._special_types(units, month_days(previous_month(month))[0], days[-1])
        on_call_days, previous_weekend_shifts = self._previous_month_load(units, month, special_types)
        turns_station_ids = frozenset(self.repository.turns_station_ids(division_id))
        fixed_turns_shifts: list[ProposedShift] = []
        fixed_station_ids: dict[tuple[UUID, date], Optional[int]] = {}
        for shift in data.fixed_shifts:
            if days[0] <= shift.date <= days[-1]:
                on_call_days[shift.resident_id].add(shift.date)
                fixed_station_ids[(shift.resident_id, shift.date)] = shift.station_id
                if shift.station_id in turns_station_ids:
                    fixed_turns_shifts.append(ProposedShift(shift.resident_id, shift.unit_id, shift.date, shift.station_id))

        solver_input = SolverInput(
            days=days,
            residents=[
                SolverResident(
                    id=resident.id,
                    unit_id=resident.unit_id,
                    is_external=resident.is_external,
                    is_generated=resident.is_generated and resident.unit_id in data.unit_ids,
                    eligible_station_ids=frozenset(resident.eligible_station_ids),
                    preferences=dict(resident.preferences),
                    previous_weekend_shifts=previous_weekend_shifts[resident.id],
                    preferred_station_ids=frozenset(resident.preferred_station_ids),
                    preferred_shift_count=resident.preferred_shift_count,
                )
                for resident in self._residents_only(data.residents)
            ],
            slots=[
                SolverSlot(
                    slot.date, slot.station_id, slot.unit_id, slot.priority_unit_id, slot.required,
                    # Only a "turns" station's day is given by the turns.
                    frozenset(slot.turn_unit_ids) if slot.station_id in turns_station_ids else frozenset(),
                    is_optional=slot.is_optional,
                )
                for slot in data.slots
            ],
            on_call_days=dict(on_call_days),
            weekend_days=weekend_days(days, special_types),
            staffing=self._staffing_rules(division_id, month, units, days, special_types),
            shift_length_hours=self.settings_service.get_general_settings(division_id).shift_length_hours,
            turns_station_ids=turns_station_ids,
            fixed_turns_shifts=fixed_turns_shifts,
            rotation_groups=self._rotation_groups(division_id, month, units),
            fixed_station_ids=fixed_station_ids,
        )
        try:
            result = solve(solver_input)
        except OnCallSolverError as e:
            raise OnCallGenerationError("on_call_generation_failed", str(e)) from e

        logger.info(
            "Generated %d on-call shifts (division_id=%s, month=%s, unit_ids=%s, unfilled_slots=%d, unhonored_wants=%d, "
            "sandwiches=%d, idle_residents=%d, shift_count_misses=%d, optimal=%s, workers=%d, time_limit=%.0fs) by %s",
            len(result.shifts), division_id, month, [str(unit_id) for unit_id in data.unit_ids], len(result.unfilled_slots),
            len(result.unhonored_wants), len(result.sandwich_days), len(result.idle_residents), len(result.shift_count_misses), result.is_optimal,
            solver_workers(), solver_input.time_limit_seconds, get_current_user_label(),
        )
        if result.skipped_phases:
            logger.warning(
                "On-call generation ran out of time for %s: the schedule may be unfair (division_id=%s, month=%s)",
                ", ".join(phase.name for phase in result.skipped_phases), division_id, month,
            )
        without_slot = set(result.wants_without_slot)
        return OnCallGenerationResponse(
            status=OnCallGenerationStatus.OPTIMAL if result.is_optimal else OnCallGenerationStatus.FEASIBLE,
            shifts=[_shift(shift) for shift in result.shifts],
            unfilled_slots=[
                OnCallUnfilledSlot(
                    date=entry.slot.date, station_id=entry.slot.station_id, unit_id=entry.slot.unit_id, missing=entry.missing,
                )
                for entry in result.unfilled_slots
            ],
            unhonored_wants=[
                OnCallUnhonoredWant(
                    resident_id=entry.resident_id, unit_id=entry.unit_id, date=entry.date,
                    reason="no_slot" if entry in without_slot else "conflict",
                )
                for entry in result.unhonored_wants
            ],
            prefer_not_shifts=[_resident_day(entry) for entry in result.prefer_not_shifts],
            sandwich_days=[_resident_day(entry) for entry in result.sandwich_days],
            daily_staffing_shortages=[_shortage(entry) for entry in result.shortages if not entry.is_nurtured],
            nurtured_shortages=[_shortage(entry) for entry in result.shortages if entry.is_nurtured],
            idle_residents=[
                OnCallIdleResident(resident_id=entry.resident_id, unit_id=entry.unit_id, reason=entry.reason.value)
                for entry in result.idle_residents
            ],
            shift_count_misses=[
                OnCallShiftCountMiss(
                    resident_id=entry.resident_id, unit_id=entry.unit_id, preferred=entry.preferred, given=entry.given,
                )
                for entry in result.shift_count_misses
            ],
        )

    # --- Replacements ---

    def suggest_replacements(
        self, division_id: UUID, month: str, data: OnCallReplacementRequest,
    ) -> OnCallReplacementResponse:
        """Who could take one slot of `data.unit_id`, moving as few of the page's current shifts as possible. Nothing
        is saved: the page applies the chosen option to its draft."""
        units = self.repository.residents_units(division_id)
        days = month_days(month)
        if not days[0] <= data.date <= days[-1]:
            raise OnCallGenerationError("on_call_slot_outside_month", f"The slot's date {data.date} isn't in the month")
        shifts = {
            ProposedShift(shift.resident_id, shift.unit_id, shift.date, shift.station_id): shift.is_movable
            for shift in data.current_shifts
            if shift.station_id is not None and days[0] <= shift.date <= days[-1]
        }
        left = [
            shift for shift in shifts
            if shift.resident_id == data.leaving_resident_id
            and (shift.date, shift.station_id, shift.unit_id) == (data.date, data.station_id, data.unit_id)
        ]
        current = [shift for shift in shifts if shift not in left]
        if any(shift.resident_id == data.leaving_resident_id and shift.date == data.date for shift in current):
            raise OnCallGenerationError(
                "on_call_replaced_resident_on_call", "The resident to replace is on call at another station that day",
            )

        special_types = self._special_types(units, month_days(previous_month(month))[0], days[-1])
        on_call_days, previous_weekend_shifts = self._previous_month_load(units, month, special_types)
        replacement_input = ReplacementInput(
            base=SolverInput(
                days=days,
                residents=[
                    SolverResident(
                        id=resident.id,
                        unit_id=resident.unit_id,
                        is_external=resident.is_external,
                        is_generated=True,
                        eligible_station_ids=frozenset(resident.eligible_station_ids),
                        preferences=dict(resident.preferences),
                        previous_weekend_shifts=previous_weekend_shifts[resident.id],
                    )
                    for resident in self._residents_only(data.residents) if resident.unit_id == data.unit_id
                ],
                slots=[],
                on_call_days=dict(on_call_days),
                weekend_days=weekend_days(days, special_types),
                staffing=self._staffing_rules(division_id, month, units, days, special_types),
                shift_length_hours=self.settings_service.get_general_settings(division_id).shift_length_hours,
                turns_station_ids=frozenset(self.repository.turns_station_ids(division_id)),
            ),
            slot=SolverSlot(data.date, data.station_id, data.unit_id, None, 1),
            current_shifts=current,
            movable_shifts=frozenset(shift for shift in current if shifts[shift]),
            leaving_resident_id=data.leaving_resident_id,
        )
        try:
            options = find_replacements(replacement_input)
        except OnCallSolverError as e:
            raise OnCallGenerationError("on_call_replacement_failed", str(e)) from e
        logger.info(
            "Suggested %d on-call replacements (division_id=%s, unit_id=%s, date=%s, station_id=%s, leaving=%s) by %s",
            len(options), division_id, data.unit_id, data.date, data.station_id, data.leaving_resident_id is not None,
            get_current_user_label(),
        )
        return OnCallReplacementResponse(options=[_replacement_option(option, left) for option in options])

    @staticmethod
    def _validate(units: list[GenerationUnit], days: list[date], data: OnCallGenerationRequest) -> None:
        unit_ids = {unit.id for unit in units}
        unknown = set(data.unit_ids) - unit_ids
        if unknown:
            raise OnCallGenerationError(
                "on_call_unit_not_in_division", f"Unit(s) not in this division: {sorted(str(u) for u in unknown)}",
            )
        for slot in data.slots:
            if slot.is_optional:
                # Another unit's day, offered to the station's priority unit: that one must be generated.
                if slot.unit_id not in unit_ids or slot.priority_unit_id not in data.unit_ids or slot.turn_unit_ids:
                    raise OnCallGenerationError(
                        "on_call_optional_slot_invalid", "An optional slot must be offered to a generated priority unit",
                    )
            elif slot.unit_id not in data.unit_ids or not set(slot.turn_unit_ids) <= set(data.unit_ids):
                raise OnCallGenerationError("on_call_slot_unit_not_generated", "A slot belongs to a unit not being generated")
            if not days[0] <= slot.date <= days[-1]:
                raise OnCallGenerationError("on_call_slot_outside_month", f"A slot's date {slot.date} isn't in the month")
