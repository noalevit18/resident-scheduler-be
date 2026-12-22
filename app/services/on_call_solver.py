"""The on-call generator's optimization model (OR-Tools CP-SAT). Pure: no database, no request objects.

Hard rules (never broken): a resident takes only stations they're eligible for — and, when stations are preferred for
them this month, only those — of their unit's slots (or a priority unit's slot on a day they asked for), never on a
"can't" day, at most one shift a day and never two days in a row (the current shifts and the previous month's last days
included).

Everything else is a penalty, so the model always has a solution, in this order (see Phase: each is optimized only
among the best schedules of those before it):
an unfilled slot > a priority unit's resident's unhonored want of its "turns" station > an unhonored want / prefer > a
nurtured unit below its rotational minimum > a sandwich > an external physician's shifts off their number (then their
sandwiches, then their shifts close together) > uneven days of each "turns" station per resident who can
take it, between its turn units (then a unit's two days of it in a row, then their weekend days) > a resident's shifts
off the number preferred for them this month > uneven shifts in each "turns" station among a unit's residents who can take it > uneven weekend shifts
(counting the previous month's) > uneven total shifts > many of a rotation's residents out of the daily schedule for
on-call the same day > a "prefer not" day > a resident's shifts close together (rather than spread over the month) > a
versatile resident in a station others could take > a unit short of residents for its daily schedule > the busiest
resident's shift count > a resident at the same station again and again.

Wanted days next to each other can't all be had (never two days in a row): either will do, so a shift on one honors the
other too. Taking two of them around a third would only add a sandwich.

External physicians aren't shared out like the residents: they get the days they want, and nothing else unless a number
of shifts is preferred for them this month — then other days they can take (no "can't") make up the rest, never past
that number unless their wanted days alone pass it: their unit's slots, or its priority stations' days of other units
(SolverSlot.is_optional when those units aren't generated), spread out — a sandwich only where other days won't do.
They're picked before the turn units share the rest of those stations' days.

A "turns" station's day still to give (SolverSlot.turn_unit_ids) goes to whichever of its turn units the balance
picks, after the priority unit's residents' wants. The phases up to the turn units' balance are solved for the whole
division; the later ones, each about a unit's own residents, unit by unit.

Evenness is the sum of squares of the unit's residents' counts: each shift goes to whoever has fewest, so a resident
away much of the month still gets as many as their remaining days allow without sandwiches.
"""
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import Enum, IntEnum
from typing import Iterable, Optional, Union
from uuid import UUID

from ortools.sat.python import cp_model

logger = logging.getLogger(__name__)

WANT = 2
PREFER = 1
PREFER_NOT = -1
CANT = -2
# A shorter shift ends before the next morning's schedule starts: the resident misses that day's schedule too.
FULL_SHIFT_HOURS = 26


class Phase(IntEnum):
    """The model is solved phase by phase: each one is optimized only among the best schedules of those before it."""
    REQUIRED = 0  # stations filled, wants (a priority unit's in its "turns" stations first), minimums, sandwiches
    # External physicians with a number of shifts preferred for them given it, rather without sandwiches, spread out —
    # before the turn units share what's left of the stations they take too.
    EXTERNALS = 1
    # Each "turns" station's days shared by its turn units so their residents' totals are even across the units, then
    # their weekends likewise.
    TURN_UNITS = 2
    SHIFT_COUNTS = 3  # residents with a number of shifts preferred for them this month given it
    TURNS = 4  # each "turns" station's days even among the unit's residents who can take it
    WEEKENDS = 5
    TOTALS = 6
    # With the weekends and totals as even as they get, a unit's extra weekend days go to its residents with fewer shifts.
    WEEKEND_LOAD = 7
    ROTATIONS = 8  # each day's residents out of the daily schedule for on-call spread over the rotations
    PREFER_NOT = 9  # a resident's "prefer not" days avoided
    SPREAD = 10  # each resident's shifts spread over the month
    REST = 11  # versatile residents saved for their stations, then daily staffing, fewer shifts and station variety


# Solved for the whole division; the others, each about a unit's own residents, unit by unit.
DIVISION_PHASES = frozenset({Phase.REQUIRED, Phase.EXTERNALS, Phase.TURN_UNITS})

# A phase's share of the time left: the first decides the most, and the later ones start from its schedule.
PHASE_TIME_SHARE = {
    Phase.REQUIRED: 4, Phase.EXTERNALS: 1, Phase.TURN_UNITS: 1, Phase.SHIFT_COUNTS: 1, Phase.TURNS: 1, Phase.WEEKENDS: 1, Phase.TOTALS: 2,
    Phase.WEEKEND_LOAD: 1, Phase.ROTATIONS: 1, Phase.PREFER_NOT: 1, Phase.SPREAD: 2, Phase.REST: 1,
}


# Phase.REQUIRED: each outweighs anything a single change can gain in the ones after it.
UNFILLED_SLOT_WEIGHT = 1_000_000
WANT_WEIGHT = {WANT: 10_000, PREFER: 6_000}
# A priority unit's resident asking for a day of its "turns" station: granted before anyone else's want.
PRIORITY_WANT_WEIGHT = 100_000
NURTURED_SHORTAGE_WEIGHT = 100
SANDWICH_WEIGHT = 1
# Phase.REST: per shift, × the resident's share of each other station's eligible residents (see add_versatility);
# above the goals after it, each weighing 4 times the next.
VERSATILITY_WEIGHT = 10_000
MAX_VERSATILITY_COST = 9 * VERSATILITY_WEIGHT
DAILY_STAFFING_WEIGHT = 16
FEWER_SHIFTS_WEIGHT = 4
STATION_VARIETY_WEIGHT = 1
# Phase.TURN_UNITS: the turn units' residents' totals weigh more than a unit's two days in a row of a station can, and
# those more than all their weekend days can (see add_turn_unit_balance).
TURN_DAY_WEIGHT = 12_000
TURN_IN_A_ROW_WEIGHT = 480
TURN_WEEKEND_WEIGHT = 12
# Phase.ROTATIONS: a rotation's residents out on a day weigh this over its size, so a small rotation (whose daily
# schedule a few leave empty) has fewer out than a large one.
ROTATION_OUT_SCALE = 120
# Phase.SPREAD: a resident's shifts beyond one in this many days in a row.
SPREAD_WINDOW_DAYS = 6
# A preferred number of shifts below this share of the unit's average is ignored: asking for far fewer shifts than
# everyone else gets isn't a preference the generator weighs (e.g. with 4.5 on average, 2 is ignored and 3 isn't).
MIN_PREFERRED_SHARE_OF_AVERAGE = 2 / 3

# By environment, as they depend on its CPU: more workers than vCPUs slow each other down, until whole phases end with
# no result and their goals (even turns, fair totals…) are skipped.
WORKERS_ENV = "ON_CALL_SOLVER_WORKERS"
TIME_LIMIT_ENV = "ON_CALL_SOLVER_TIME_LIMIT_SECONDS"
DEFAULT_WORKERS = 2
DEFAULT_TIME_LIMIT_SECONDS = 40

Expr = Union[int, cp_model.LinearExpr]


def _positive_int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if not raw:
        return default
    if raw.strip().isdecimal() and int(raw) > 0:
        return int(raw)
    logger.warning("Ignoring %s=%r: not a positive whole number, using %d", name, raw, default)
    return default


def solver_workers() -> int:
    return _positive_int_env(WORKERS_ENV, DEFAULT_WORKERS)


def solver_time_limit_seconds() -> float:
    return float(_positive_int_env(TIME_LIMIT_ENV, DEFAULT_TIME_LIMIT_SECONDS))


@dataclass(frozen=True)
class SolverResident:
    id: UUID
    unit_id: UUID
    is_external: bool
    is_generated: bool
    eligible_station_ids: frozenset[int]
    # 2 = want, 1 = prefer, -1 = prefer not, -2 = can't; a missing day is "can".
    preferences: dict[date, int]
    previous_weekend_shifts: int = 0
    # Of the eligible stations, the only ones the generator gives them this month (none: any eligible one).
    preferred_station_ids: frozenset[int] = frozenset()
    # How many shifts this month (the current ones included) they're best given; None: their fair share (an external
    # physician: only the days they want).
    preferred_shift_count: Optional[int] = None

    def can_be_given(self, station_id: int) -> bool:
        """Whether the generator may give them the station: eligible, and preferred for them if any is."""
        return station_id in self.eligible_station_ids and (
            not self.preferred_station_ids or station_id in self.preferred_station_ids
        )


@dataclass(frozen=True)
class SolverSlot:
    date: date
    station_id: int
    unit_id: UUID
    priority_unit_id: Optional[UUID]
    required: int
    # A "turns" station's day still to give: one of these units takes it (shared by their
    # eligible residents) — unless the priority unit's residents ask for it. Empty: the day is `unit_id`'s.
    turn_unit_ids: frozenset[UUID] = frozenset()
    # A day of another unit (`unit_id`, not generated) the priority unit may take for its residents: only they take it,
    # and left empty, nothing's missing.
    is_optional: bool = False


@dataclass(frozen=True)
class StaffingRule:
    """Of `resident_ids`, at least `required_by_date[day]` must be free for the unit's daily schedule that day;
    `absent_by_date[day]` are out of it anyway (vacation, army…). `linked_station_ids_by_date[day]`: on a weekend day, the
    on-call stations whose residents work in the unit's daily schedule that day, being linked to its stations."""
    unit_id: UUID
    is_nurtured: bool
    resident_ids: frozenset[UUID]
    required_by_date: dict[date, int]
    absent_by_date: dict[date, frozenset[UUID]] = field(default_factory=dict)
    linked_station_ids_by_date: dict[date, frozenset[int]] = field(default_factory=dict)


@dataclass
class SolverInput:
    days: list[date]
    residents: list[SolverResident]
    slots: list[SolverSlot]
    # The days each resident is already on call: this month's current shifts and the previous month's last days.
    on_call_days: dict[UUID, set[date]]
    weekend_days: frozenset[date]
    staffing: list[StaffingRule]
    shift_length_hours: int
    # Stations distributed by turns; and the month's current shifts in them, counted in their balance.
    turns_station_ids: frozenset[int] = frozenset()
    fixed_turns_shifts: list["ProposedShift"] = field(default_factory=list)
    # The residents on each rotation this month (a unit's own department one included): whose on-call days, each day,
    # are spread over the rotations.
    rotation_groups: list[frozenset[UUID]] = field(default_factory=list)
    # The on-call station of each of the month's current shifts, by resident and day.
    fixed_station_ids: dict[tuple[UUID, date], Optional[int]] = field(default_factory=dict)
    time_limit_seconds: float = field(default_factory=solver_time_limit_seconds)


@dataclass(frozen=True)
class ProposedShift:
    resident_id: UUID
    unit_id: UUID
    date: date
    station_id: int


@dataclass(frozen=True)
class ResidentDay:
    resident_id: UUID
    unit_id: UUID
    date: date


@dataclass(frozen=True)
class UnfilledSlot:
    slot: SolverSlot
    missing: int


@dataclass(frozen=True)
class Shortage:
    unit_id: UUID
    is_nurtured: bool
    date: date
    available: int
    required: int


class IdleReason(str, Enum):
    """Why a generated unit's resident can't be given any shift."""
    NO_ELIGIBLE_STATION = "no_eligible_station"  # eligible for (or preferred) none of the stations their unit populates
    NO_OPEN_DAY = "no_open_day"  # eligible, but "can't" (or next to a current shift) on every such day


@dataclass(frozen=True)
class IdleResident:
    resident_id: UUID
    unit_id: UUID
    reason: IdleReason


@dataclass(frozen=True)
class ShiftCountMiss:
    """A resident given another number of shifts this month (the current ones included) than preferred for them."""
    resident_id: UUID
    unit_id: UUID
    preferred: int
    given: int


@dataclass
class SolverResult:
    is_optimal: bool
    shifts: list[ProposedShift] = field(default_factory=list)
    unfilled_slots: list[UnfilledSlot] = field(default_factory=list)
    unhonored_wants: list[ResidentDay] = field(default_factory=list)
    # Of unhonored_wants, those with no slot the resident could take that day: none of their unit's stations they're
    # eligible for that day (another unit's turn, a station they aren't certified for), or next to a current shift.
    wants_without_slot: list[ResidentDay] = field(default_factory=list)
    prefer_not_shifts: list[ResidentDay] = field(default_factory=list)
    sandwich_days: list[ResidentDay] = field(default_factory=list)
    shortages: list[Shortage] = field(default_factory=list)
    idle_residents: list[IdleResident] = field(default_factory=list)
    shift_count_misses: list[ShiftCountMiss] = field(default_factory=list)
    # The phases time ran out on before any result, for a unit at least: their goals weren't optimized.
    skipped_phases: list[Phase] = field(default_factory=list)


class OnCallSolverError(Exception):
    """The solver found no schedule within its time limit."""


class OnCallNoScheduleError(OnCallSolverError):
    """No schedule keeps the hard rules (only where every slot must be filled: the generator may leave some)."""


def most_apart(days: Iterable[date]) -> int:
    """How many of `days` a resident can be on call, never two days in a row: greedily, the earliest each time."""
    most, last = 0, None
    for day in sorted(days):
        if last is None or (day - last).days > 1:
            most, last = most + 1, day
    return most


def solve(data: SolverInput) -> SolverResult:
    return OnCallModel(data).solve()


class OnCallModel:
    # What's optimized, in order.
    phases: tuple[Phase, ...] = tuple(Phase)

    def __init__(self, data: SolverInput):
        self.data = data
        self.model = cp_model.CpModel()
        self.residents = {resident.id: resident for resident in data.residents}
        self.month_days = set(data.days)
        # (resident, slot index) -> taken; and per resident and day, their variables.
        self.assign: dict[tuple[UUID, int], cp_model.IntVar] = {}
        self.day_vars: dict[tuple[UUID, date], list[cp_model.IntVar]] = {}
        self.objectives: dict[Phase, list[Expr]] = {phase: [] for phase in Phase}
        self.slot_shortages: list[tuple[int, Expr]] = []
        self.staffing_terms: list[tuple[StaffingRule, date, int, int, Expr]] = []
        self.sandwich_vars: list[tuple[SolverResident, date, cp_model.IntVar]] = []
        # Per resident, the days they may take their unit's priority "turns" station on, asking for it.
        self.priority_days: dict[UUID, set[date]] = {}
        # Per "turns" station and turn unit, the days still to give and whether the unit takes each.
        self.turn_days: dict[tuple[int, UUID], list[tuple[date, cp_model.IntVar]]] = {}
        self._preferred_counts: Optional[dict[UUID, int]] = None

    # --- Building blocks ---

    def penalize(self, phase: Phase, term: Expr) -> None:
        self.objectives[phase].append(term)

    def is_fixed(self, resident_id: UUID, day: date) -> bool:
        return day in self.data.on_call_days.get(resident_id, set())

    def on_call(self, resident_id: UUID, day: date) -> Expr:
        """1 when the resident is on call that day: a current shift, or a proposed one."""
        if self.is_fixed(resident_id, day):
            return 1
        return sum(self.day_vars.get((resident_id, day), []))

    def preference(self, resident: Optional[SolverResident], day: date) -> int:
        return resident.preferences.get(day, 0) if resident else 0

    @staticmethod
    def is_slot_unit(resident: SolverResident, slot: SolverSlot) -> bool:
        """Whether the slot is the resident's unit's: its own, or — a "turns" day still to give — one of its turn units."""
        return resident.unit_id in slot.turn_unit_ids if slot.turn_unit_ids else resident.unit_id == slot.unit_id

    def is_priority_request(self, resident: SolverResident, slot: SolverSlot) -> bool:
        """The priority unit's resident taking another unit's day of its station: one they asked for — or, for an
        external physician with a number of shifts preferred for them, any day they can (to make it up)."""
        return (
            slot.priority_unit_id == resident.unit_id
            and not self.is_slot_unit(resident, slot)
            and (
                self.preference(resident, slot.date) >= PREFER
                or (resident.is_external and resident.preferred_shift_count is not None)
            )
        )

    def can_take(self, resident: SolverResident, slot: SolverSlot) -> bool:
        preference = self.preference(resident, slot.date)
        return (
            resident.is_generated
            and (self.is_priority_request(resident, slot) or (not slot.is_optional and self.is_slot_unit(resident, slot)))
            and resident.can_be_given(slot.station_id)
            and preference != CANT
            and not any(self.is_fixed(resident.id, slot.date + timedelta(days=offset)) for offset in (-1, 0, 1))
            # With no number of shifts preferred for them, an external physician takes only the days they want.
            and (not resident.is_external or resident.preferred_shift_count is not None or self.is_wanted(resident, slot.date))
        )

    # --- Rules ---

    def add_slots(self) -> None:
        for index, slot in enumerate(self.data.slots):
            taken = []
            by_turn_unit: dict[UUID, list[cp_model.IntVar]] = {}
            for resident in self.data.residents:
                if not self.can_take(resident, slot):
                    continue
                var = self.model.NewBoolVar(f"x_{resident.id}_{index}")
                self.assign[(resident.id, index)] = var
                self.day_vars.setdefault((resident.id, slot.date), []).append(var)
                taken.append(var)
                if self.is_priority_request(resident, slot) and slot.station_id in self.data.turns_station_ids:
                    self.priority_days.setdefault(resident.id, set()).add(slot.date)
                elif slot.turn_unit_ids:
                    by_turn_unit.setdefault(resident.unit_id, []).append(var)
                if self.preference(resident, slot.date) == PREFER_NOT:
                    self.penalize(Phase.PREFER_NOT, var)
            if slot.is_optional:
                self.model.Add(sum(taken) <= slot.required)
                continue
            shortage = self.model.NewIntVar(0, slot.required, f"unfilled_{index}")
            self.model.Add(sum(taken) + shortage == slot.required)
            self.penalize(Phase.REQUIRED, UNFILLED_SLOT_WEIGHT * shortage)
            self.slot_shortages.append((index, shortage))
            self.add_turn_choice(index, slot, by_turn_unit)

    def add_turn_choice(self, index: int, slot: SolverSlot, by_turn_unit: dict[UUID, list[cp_model.IntVar]]) -> None:
        """A "turns" day still to give goes to one turn unit: only its residents take it."""
        chosen = []
        for unit_id, variables in sorted(by_turn_unit.items(), key=lambda item: str(item[0])):
            takes = self.model.NewBoolVar(f"turn_{index}_{unit_id}")
            for var in variables:
                self.model.AddImplication(var, takes)
            self.model.Add(takes <= sum(variables))
            chosen.append(takes)
            self.turn_days.setdefault((slot.station_id, unit_id), []).append((slot.date, takes))
        if len(chosen) > 1:
            self.model.AddAtMostOne(chosen)

    def add_one_shift_a_day_and_no_back_to_back(self) -> None:
        for (resident_id, day), variables in self.day_vars.items():
            self.model.AddAtMostOne(variables)
            following = self.day_vars.get((resident_id, day + timedelta(days=1)), [])
            if following:
                self.model.Add(sum(variables) + sum(following) <= 1)

    def is_wanted(self, resident: SolverResident, day: date) -> bool:
        return day in self.month_days and self.preference(resident, day) >= PREFER

    def honoring(self, resident: SolverResident, day: date) -> Expr:
        """How many of the resident's shifts honor their want of `day`: that day's, or — wanted days next to each
        other can't all be had, so either will do — a wanted day next to it. A priority unit's resident's want of its
        "turns" station is for that day only."""
        if self.preference(resident, day) == WANT and day in self.priority_days.get(resident.id, set()):
            return self.on_call(resident.id, day)
        return sum(
            self.on_call(resident.id, other)
            for other in (day - timedelta(days=1), day, day + timedelta(days=1))
            if other == day or self.is_wanted(resident, other)
        )

    def add_wants(self) -> None:
        for resident in self.data.residents:
            if not resident.is_generated:
                continue
            for day, preference in resident.preferences.items():
                if preference < PREFER or day not in self.month_days or self.is_fixed(resident.id, day):
                    continue
                is_priority = preference == WANT and day in self.priority_days.get(resident.id, set())
                weight = PRIORITY_WANT_WEIGHT if is_priority else WANT_WEIGHT[preference]
                honoring = self.honoring(resident, day)
                if isinstance(honoring, int):
                    # Honored by a current shift next to it, or with no slot they can take: a constant.
                    self.penalize(Phase.REQUIRED, weight * (1 - min(honoring, 1)))
                    continue
                honored = self.model.NewBoolVar(f"honored_{resident.id}_{day}")
                self.model.Add(honored <= honoring)
                self.penalize(Phase.REQUIRED, weight * (1 - honored))

    def add_sandwiches(self) -> None:
        first_day = min(self.data.days)
        for resident in self.data.residents:
            # An external physician's sandwiches are allowed: avoided only among the days making up their number of
            # shifts (see add_external_sandwiches).
            if not resident.is_generated or resident.is_external:
                continue
            for day in [first_day - timedelta(days=2), first_day - timedelta(days=1), *self.data.days]:
                before, after = self.on_call(resident.id, day), self.on_call(resident.id, day + timedelta(days=2))
                if isinstance(before, int) and isinstance(after, int):
                    continue
                sandwich = self.model.NewBoolVar(f"sandwich_{resident.id}_{day}")
                self.model.Add(sandwich >= before + after - 1)
                self.penalize(Phase.REQUIRED, SANDWICH_WEIGHT * sandwich)
                self.sandwich_vars.append((resident, day + timedelta(days=1), sandwich))

    def add_external_limits(self) -> None:
        """An external physician with a number of shifts preferred for them takes a day they didn't ask for only to make
        it up: with any such day, their shifts (the current ones included) are at most that number."""
        for resident in self.data.residents:
            if not resident.is_generated or not resident.is_external or resident.preferred_shift_count is None:
                continue
            unasked = [
                var for day in self.data.days if not self.is_wanted(resident, day)
                for var in self.day_vars.get((resident.id, day), [])
            ]
            if not unasked:
                continue
            total = sum(self.on_call(resident.id, day) for day in self.data.days)
            makes_up = self.model.NewBoolVar(f"external_makes_up_{resident.id}")
            self.model.Add(sum(unasked) == 0).OnlyEnforceIf(makes_up.Not())
            self.model.Add(total <= resident.preferred_shift_count).OnlyEnforceIf(makes_up)

    def add_versatility(self) -> None:
        """A station goes to whoever can cover the fewest others: a shift costs, per other station the resident could
        cover, their share of its eligible residents — so the few who can cover a station stay free for it."""
        stations_of: dict[UUID, set[int]] = {}
        for resident_id, index in self.assign:
            stations_of.setdefault(resident_id, set()).add(self.data.slots[index].station_id)
        eligible_count: dict[int, int] = {}
        for stations in stations_of.values():
            for station_id in stations:
                eligible_count[station_id] = eligible_count.get(station_id, 0) + 1
        for (resident_id, index), var in self.assign.items():
            station_id = self.data.slots[index].station_id
            others = stations_of[resident_id] - {station_id}
            cost = round(VERSATILITY_WEIGHT * sum(1 / eligible_count[other] for other in others))
            if cost:
                self.penalize(Phase.REST, min(cost, MAX_VERSATILITY_COST) * var)

    def add_staffing(self) -> None:
        """A unit's residents on call the day before miss its daily schedule — and, with a short shift, those on call
        that day. On a weekend day (Friday, Saturday, holiday or its eve), whoever is on call at a station linked to one
        of the unit's works it, and isn't missed."""
        stations_on: dict[tuple[UUID, date], list[tuple[int, cp_model.IntVar]]] = {}
        for (resident_id, index), var in self.assign.items():
            slot = self.data.slots[index]
            stations_on.setdefault((resident_id, slot.date), []).append((slot.station_id, var))

        def on_call_elsewhere(resident_id: UUID, day: date, linked: frozenset[int]) -> Expr:
            if self.is_fixed(resident_id, day):
                return int(self.data.fixed_station_ids.get((resident_id, day)) not in linked)
            return sum(var for station_id, var in stations_on.get((resident_id, day), []) if station_id not in linked)

        misses_same_day = self.data.shift_length_hours < FULL_SHIFT_HOURS
        for rule in self.data.staffing:
            for day, required in rule.required_by_date.items():
                # An on-call "can't" isn't an absence: only a blocking constraint keeps one out of the daily schedule.
                present = sorted(rule.resident_ids - rule.absent_by_date.get(day, frozenset()), key=str)
                absent: Expr = sum(self.on_call(rid, day - timedelta(days=1)) for rid in present)
                if misses_same_day:
                    is_weekend = day in self.data.weekend_days
                    linked = rule.linked_station_ids_by_date.get(day, frozenset()) if is_weekend else frozenset()
                    absent += sum(on_call_elsewhere(rid, day, linked) for rid in present)
                if isinstance(absent, int):
                    self.staffing_terms.append((rule, day, len(present), required, absent))
                    continue
                shortage = self.model.NewIntVar(0, required, f"short_{rule.unit_id}_{day}")
                self.model.Add(shortage >= required - len(present) + absent)
                if rule.is_nurtured:
                    self.penalize(Phase.REQUIRED, NURTURED_SHORTAGE_WEIGHT * shortage)
                else:
                    self.penalize(Phase.REST, DAILY_STAFFING_WEIGHT * shortage)
                self.staffing_terms.append((rule, day, len(present), required, absent))

    def unit_members(self) -> dict[UUID, list[SolverResident]]:
        """Per generated unit, its residents who can be on call (external physicians aside): whom fairness is among."""
        members: dict[UUID, list[SolverResident]] = {}
        for resident in self.data.residents:
            if resident.is_generated and not resident.is_external and any(
                self.day_vars.get((resident.id, day)) or self.is_fixed(resident.id, day) for day in self.data.days
            ):
                members.setdefault(resident.unit_id, []).append(resident)
        return members

    def add_turn_unit_balance(self) -> None:
        """The "turns" stations' days still to give, shared by their turn units so that the residents of the units
        sharing a station end the month with even totals across those units (not only within each): a unit whose
        residents have fewer of its own slots to take gets more of the shared days. Then no unit's two days of a station
        in a row, then the residents' weekends shared likewise. Who has a number of shifts preferred for them isn't in
        the totals' evenness: held to that number above all, so the shared days neither pile up on them nor are taken
        from them (their weekends are evened like everyone's)."""
        fixed_days: dict[tuple[int, UUID], set[date]] = {}
        for shift in self.data.fixed_turns_shifts:
            fixed_days.setdefault((shift.station_id, shift.unit_id), set()).add(shift.date)
        for (station_id, unit_id), days in sorted(self.turn_days.items(), key=lambda item: (item[0][0], str(item[0][1]))):
            had = fixed_days.get((station_id, unit_id), set())
            name = f"turn_unit_{station_id}_{unit_id}"
            # Turns take turns: the unit's day right after another of its days of the station costs.
            takes_on = dict(days)
            for day, takes in days:
                following = day + timedelta(days=1)
                if following in takes_on:
                    both = self.model.NewBoolVar(f"{name}_twice_{day}")
                    self.model.Add(both >= takes + takes_on[following] - 1)
                    self.penalize(Phase.TURN_UNITS, TURN_IN_A_ROW_WEIGHT * both)
                elif following in had:
                    self.penalize(Phase.TURN_UNITS, TURN_IN_A_ROW_WEIGHT * takes)
                if day - timedelta(days=1) in had:
                    self.penalize(Phase.TURN_UNITS, TURN_IN_A_ROW_WEIGHT * takes)
        units_by_station: dict[int, set[UUID]] = {}
        for station_id, unit_id in self.turn_days:
            units_by_station.setdefault(station_id, set()).add(unit_id)
        # Units sharing a station with another, joined (A shares with B, B with C: all three compared).
        groups: list[set[UUID]] = []
        for units in units_by_station.values():
            if len(units) < 2:
                continue
            touching = [group for group in groups if group & units]
            merged = set(units).union(*touching)
            groups = [group for group in groups if not group & units] + [merged]
        preferred = self.preferred_counts()
        members_by_unit = self.unit_members()
        # A shift off a preferred number weighs more than any one shift's move can change the evenness.
        count_weight = TURN_DAY_WEIGHT * (2 * len(self.data.days) + 1)
        for group in groups:
            in_group = [resident for unit_id in sorted(group, key=str) for resident in members_by_unit.get(unit_id, [])]
            for resident in in_group:
                if resident.id in preferred:
                    self.add_shift_count(Phase.TURN_UNITS, resident.id, preferred[resident.id], weight=count_weight)
            members = [resident for resident in in_group if resident.id not in preferred]
            label = "_".join(sorted(str(unit_id)[:8] for unit_id in group))
            self.add_evenness(Phase.TURN_UNITS, f"turn_units_{label}", members, self.data.days, with_previous=False,
                              weight=TURN_DAY_WEIGHT)
            self.add_evenness(Phase.TURN_UNITS, f"turn_units_weekends_{label}", in_group, sorted(self.data.weekend_days),
                              with_previous=True, weight=TURN_WEEKEND_WEIGHT)

    def turn_unit_eligible_counts(self) -> dict[tuple[int, UUID], int]:
        """Per "turns" station and turn unit, how many of its residents (external physicians aside) share its days: those
        who can take one still to give, or already have one."""
        sharing: dict[tuple[int, UUID], set[UUID]] = {key: set() for key in self.turn_days}
        takers = [(resident_id, self.data.slots[index].station_id) for resident_id, index in self.assign]
        holders = [(shift.resident_id, shift.station_id) for shift in self.data.fixed_turns_shifts]
        for resident_id, station_id in takers + holders:
            resident = self.residents.get(resident_id)
            if resident is not None and not resident.is_external and (station_id, resident.unit_id) in sharing:
                sharing[(station_id, resident.unit_id)].add(resident_id)
        return {key: max(1, len(resident_ids)) for key, resident_ids in sharing.items()}

    def add_turns_balance(self) -> None:
        """Each "turns" station's days, among each unit's residents who can take it: as even as they can be."""
        by_resident: dict[tuple[UUID, int], list[tuple[date, cp_model.IntVar]]] = {}
        for (resident_id, index), var in self.assign.items():
            slot = self.data.slots[index]
            if slot.station_id in self.data.turns_station_ids:
                by_resident.setdefault((resident_id, slot.station_id), []).append((slot.date, var))
        fixed: dict[tuple[UUID, int], int] = {}
        for shift in self.data.fixed_turns_shifts:
            fixed[(shift.resident_id, shift.station_id)] = fixed.get((shift.resident_id, shift.station_id), 0) + 1
        for members in self.unit_members().values():
            for resident in members:
                for station_id in sorted(self.data.turns_station_ids):
                    taken = by_resident.get((resident.id, station_id), [])
                    if taken:
                        name = f"turns_{station_id}_{resident.id}"
                        self.add_squares(Phase.TURNS, name, fixed.get((resident.id, station_id), 0), taken)

    def add_weekend_balance(self) -> None:
        for unit_id, members in self.unit_members().items():
            weekend_days = sorted(self.data.weekend_days)
            self.add_evenness(Phase.WEEKENDS, f"weekends_{unit_id}", members, weekend_days, with_previous=True)

    def add_total_balance(self) -> None:
        for unit_id, members in self.unit_members().items():
            self.add_evenness(Phase.TOTALS, f"totals_{unit_id}", members, self.data.days, with_previous=False)

    def add_weekend_load(self) -> None:
        """Each resident's month's shifts plus weekend shifts, squared: with both their totals and weekend shifts as
        even as they get, it's lowest when who has more weekend shifts has fewer shifts — so of a resident with 4 shifts
        and one with 3, the one with 3 gets the second weekend shift."""
        weekend_days = self.data.weekend_days
        for unit_id, members in self.unit_members().items():
            for resident in members:
                counted = sum(
                    1 + (day in weekend_days) for day in self.data.days if self.is_fixed(resident.id, day)
                )
                new = [(day, var) for day in self.data.days for var in self.day_vars.get((resident.id, day), [])]
                if not new:
                    continue
                weekend_new = [(day, var) for day, var in new if day in weekend_days]
                # One a day, never two in a row, each weekend one counted twice.
                most = most_apart({day for day, _ in new}) + most_apart({day for day, _ in weekend_new})
                self.add_squares(
                    Phase.WEEKEND_LOAD, f"weekend_load_{unit_id}_{resident.id}", counted, new + weekend_new, most=most,
                )

    def add_rotation_spread(self) -> None:
        """Each workday, each rotation's residents out of the daily schedule for on-call — on call the day before, and
        with a short shift that day too — as few as can be: the sum of the squares of their number, over the
        rotation's size, so they come from different rotations rather than empty one rotation's schedule."""
        misses_same_day = self.data.shift_length_hours < FULL_SHIFT_HOURS
        for number, group in enumerate(self.data.rotation_groups):
            members = sorted(group, key=str)
            weight = max(1, round(ROTATION_OUT_SCALE / len(members))) if members else 0
            for day in self.data.days:
                if day in self.data.weekend_days:
                    continue
                out_days = [day - timedelta(days=1)] + ([day] if misses_same_day else [])
                counted, new = 0, []
                for resident_id in members:
                    for out_day in out_days:
                        if self.is_fixed(resident_id, out_day):
                            counted += 1
                        else:
                            new.extend((out_day, var) for var in self.day_vars.get((resident_id, out_day), []))
                if new:
                    name = f"rotation_out_{number}_{day}"
                    self.add_squares(Phase.ROTATIONS, name, counted, new, weight=weight, most=len(new))

    def add_spread(self) -> None:
        """Penalizes each resident's shifts beyond one in any SPREAD_WINDOW_DAYS days: two shifts g days apart share
        SPREAD_WINDOW_DAYS − g windows, so the closer they are the more they cost, and spread over the month they
        aren't squeezed into part of it."""
        for resident in self.data.residents:
            if resident.is_generated:
                self.add_crowding(Phase.SPREAD, resident.id)

    def add_crowding(self, phase: Phase, resident_id: UUID, window: int = SPREAD_WINDOW_DAYS, weight: int = 1) -> None:
        """Penalizes the resident's shifts beyond one in any `window` days in a row."""
        first_day = min(self.data.days)
        starts = [first_day - timedelta(days=offset) for offset in range(window - 1, 0, -1)] + self.data.days
        for start in starts:
            count = sum(self.on_call(resident_id, start + timedelta(days=offset)) for offset in range(window))
            if isinstance(count, int):
                continue
            excess = self.model.NewIntVar(0, window, f"crowded_{phase.name}_{resident_id}_{start}")
            self.model.Add(excess >= count - 1)
            self.penalize(phase, weight * excess)

    def average_shifts(self) -> dict[UUID, float]:
        """Per generated unit, the shifts of the month each of its residents who can be on call gets on average: its
        current shifts and its slots (a "turns" day shared among its turn units as add_turn_unit_balance does), over
        those residents."""
        takers: dict[UUID, list[UUID]] = {}
        for resident in self.data.residents:
            if resident.is_generated and any(
                self.day_vars.get((resident.id, day)) or self.is_fixed(resident.id, day) for day in self.data.days
            ):
                takers.setdefault(resident.unit_id, []).append(resident.id)
        shifts: dict[UUID, float] = {unit_id: 0.0 for unit_id in takers}
        eligible = self.turn_unit_eligible_counts()
        for unit_id, resident_ids in takers.items():
            shifts[unit_id] += sum(self.is_fixed(resident_id, day) for resident_id in resident_ids for day in self.data.days)
        for slot in self.data.slots:
            if slot.is_optional:
                continue
            if not slot.turn_unit_ids:
                if slot.unit_id in shifts:
                    shifts[slot.unit_id] += slot.required
                continue
            sharing = {unit_id: eligible.get((slot.station_id, unit_id), 0) for unit_id in slot.turn_unit_ids}
            for unit_id in sharing.keys() & shifts.keys():
                shifts[unit_id] += slot.required * sharing[unit_id] / max(1, sum(sharing.values()))
        return {unit_id: shifts[unit_id] / len(resident_ids) for unit_id, resident_ids in takers.items()}

    def preferred_counts(self) -> dict[UUID, int]:
        """The preferred numbers of shifts the generator weighs: of the generated units' residents, those not far below
        their unit's average (see MIN_PREFERRED_SHARE_OF_AVERAGE)."""
        if self._preferred_counts is None:
            averages = self.average_shifts()
            counts: dict[UUID, int] = {}
            for members in self.unit_members().values():
                for resident in members:
                    preferred = resident.preferred_shift_count
                    if preferred is None:
                        continue
                    average = averages.get(resident.unit_id, 0.0)
                    if preferred < average * MIN_PREFERRED_SHARE_OF_AVERAGE:
                        logger.info(
                            "Ignoring preferred on-call shift count %d of resident_id=%s: far below the unit's average %.1f",
                            preferred, resident.id, average,
                        )
                        continue
                    counts[resident.id] = preferred
            # An external physician's number is theirs to choose, not a share of the unit's: always weighed.
            for resident in self.data.residents:
                if resident.is_generated and resident.is_external and resident.preferred_shift_count is not None:
                    counts[resident.id] = resident.preferred_shift_count
            self._preferred_counts = counts
        return self._preferred_counts

    def add_shift_count(self, phase: Phase, resident_id: UUID, preferred: int, weight: int = 1) -> None:
        total = sum(self.on_call(resident_id, day) for day in self.data.days)
        if isinstance(total, int):
            return
        off = self.model.NewIntVar(0, len(self.data.days), f"shift_count_off_{phase.name}_{resident_id}")
        self.model.Add(off >= total - preferred)
        self.model.Add(off >= preferred - total)
        self.penalize(phase, weight * off)

    def add_shift_counts(self) -> None:
        """Each resident with a number of shifts preferred for them this month: as close to it as can be."""
        for resident_id, preferred in self.preferred_counts().items():
            if not self.residents[resident_id].is_external:
                self.add_shift_count(Phase.SHIFT_COUNTS, resident_id, preferred)

    def external_counts(self) -> dict[UUID, int]:
        return {
            resident_id: preferred for resident_id, preferred in self.preferred_counts().items()
            if self.residents[resident_id].is_external
        }

    def add_externals(self) -> None:
        """Each external physician with a number of shifts preferred for them: given it, the days making it up rather
        not with a single day off between two shifts (allowed, and not reported), then spread over the month — no two
        shifts closer than the month's days over their number, where they can be.

        Moving a shift changes at most `window` windows on each side, so a sandwich outweighs that; and at most two
        sandwiches on each side, so a shift off the number outweighs those: sandwiches are avoided, but allowed when
        needed to make up the number."""
        first_day = min(self.data.days)
        for resident_id, preferred in self.external_counts().items():
            window = max(SPREAD_WINDOW_DAYS, len(self.data.days) // max(preferred, 1))
            sandwich_weight = 2 * window + 1
            self.add_shift_count(Phase.EXTERNALS, resident_id, preferred, weight=4 * sandwich_weight + 1)
            for day in [first_day - timedelta(days=2), first_day - timedelta(days=1), *self.data.days]:
                before, after = self.on_call(resident_id, day), self.on_call(resident_id, day + timedelta(days=2))
                if isinstance(before, int) and isinstance(after, int):
                    continue
                sandwich = self.model.NewBoolVar(f"external_sandwich_{resident_id}_{day}")
                self.model.Add(sandwich >= before + after - 1)
                self.penalize(Phase.EXTERNALS, sandwich_weight * sandwich)
            self.add_crowding(Phase.EXTERNALS, resident_id, window=window)

    def add_rest(self) -> None:
        self.add_versatility()
        for unit_id, members in self.unit_members().items():
            self.add_most_shifts(unit_id, {r.id: sum(self.on_call(r.id, day) for day in self.data.days) for r in members})
            for resident in members:
                self.add_station_variety(resident)

    def add_evenness(
        self, phase: "Phase", name: str, members: list[SolverResident], days: list[date], with_previous: bool,
        weight: int = 1,
    ) -> None:
        """Penalizes the sum of the squares of the members' shifts on `days` (and the previous month's weekend ones):
        with the unit's shifts set, it's lowest when they're even, and a shift does more good for whoever has fewer.
        Each new shift is a step: the k-th one beyond the c already counted adds (c+k)² − (c+k−1)² = 2(c+k) − 1."""
        for resident in members:
            counted = sum(1 for day in days if self.is_fixed(resident.id, day))
            if with_previous:
                counted += resident.previous_weekend_shifts
            new = [(day, var) for day in days for var in self.day_vars.get((resident.id, day), [])]
            if new:
                self.add_squares(phase, f"{name}_{resident.id}", counted, new, weight=weight)

    def add_squares(
        self, phase: Phase, name: str, counted: int, new: list[tuple[date, cp_model.IntVar]], weight: int = 1,
        consecutive: bool = False, most: Optional[int] = None,
    ) -> None:
        """Penalizes the square of `counted` plus how many of `new` are taken, step by step. At most `most` of them
        can be (by default, one a day — on days in a row too if `consecutive`)."""
        if most is None:
            days = sorted({day for day, _ in new})
            if consecutive:
                most = len(days)
            else:
                most = most_apart(days)
        steps = [self.model.NewBoolVar(f"{name}_{k}") for k in range(1, most + 1)]
        self.model.Add(sum(steps) == sum(var for _, var in new))
        for earlier, later in zip(steps, steps[1:]):
            self.model.AddImplication(later, earlier)
        for k, step in enumerate(steps, start=1):
            self.penalize(phase, weight * (2 * (counted + k) - 1) * step)

    def add_most_shifts(self, unit_id: UUID, totals: dict[UUID, Expr]) -> None:
        most = self.model.NewIntVar(0, len(self.data.days), f"most_shifts_{unit_id}")
        for total in totals.values():
            self.model.Add(most >= total)
        self.penalize(Phase.REST, FEWER_SHIFTS_WEIGHT * most)

    def add_station_variety(self, resident: SolverResident) -> None:
        by_station: dict[int, list[cp_model.IntVar]] = {}
        for (resident_id, index), var in self.assign.items():
            if resident_id == resident.id:
                by_station.setdefault(self.data.slots[index].station_id, []).append(var)
        if len(by_station) < 2:
            return
        most = self.model.NewIntVar(0, len(self.data.days), f"most_station_{resident.id}")
        for variables in by_station.values():
            self.model.Add(most >= sum(variables))
        self.penalize(Phase.REST, STATION_VARIETY_WEIGHT * most)

    # --- Solving ---

    def solve(self) -> SolverResult:
        self.add_slots()
        self.add_one_shift_a_day_and_no_back_to_back()
        self.add_wants()
        self.add_sandwiches()
        self.add_external_limits()
        self.add_staffing()
        # Each phase's own variables join the model only when it's solved: earlier, they'd only slow the search.
        builders = {
            Phase.EXTERNALS: [self.add_externals],
            Phase.TURN_UNITS: [self.add_turn_unit_balance],
            Phase.SHIFT_COUNTS: [self.add_shift_counts],
            Phase.TURNS: [self.add_turns_balance],
            Phase.WEEKENDS: [self.add_weekend_balance],
            Phase.TOTALS: [self.add_total_balance],
            Phase.WEEKEND_LOAD: [self.add_weekend_load],
            Phase.ROTATIONS: [self.add_rotation_spread],
            Phase.SPREAD: [self.add_spread],
            Phase.REST: [self.add_rest],
        }

        deadline = time.monotonic() + self.data.time_limit_seconds
        # With no number of shifts preferred for anyone, its phase would only take the others' time.
        has_shift_counts = len(self.preferred_counts()) > len(self.external_counts())
        has_externals = bool(self.external_counts())
        phases = tuple(
            phase for phase in self.phases
            if (phase != Phase.SHIFT_COUNTS or has_shift_counts) and (phase != Phase.EXTERNALS or has_externals)
        )
        best: Optional[cp_model.CpSolver] = None
        is_optimal = True
        skipped: list[Phase] = []
        for position, phase in enumerate(phases):
            time_left = deadline - time.monotonic()
            if best is not None and time_left <= 0:
                is_optimal = False
                skipped.extend(later for later in phases[position:] if later not in skipped)
                break
            for build in builders.get(phase, []):
                build()
            objective = sum(self.objectives[phase])
            if isinstance(objective, int):
                continue
            self.model.Minimize(objective)
            # Its share of the time left; a phase done early leaves the rest to the next ones.
            share = PHASE_TIME_SHARE[phase] / sum(PHASE_TIME_SHARE[later] for later in phases[position:])
            phase_deadline = time.monotonic() + max(time_left, 1.0) * share
            # The division's phases are solved whole: wants, stations and turns cross units. The later ones are each
            # unit's own (its residents' fairness and spread), so each unit is solved in turn, the others' shifts
            # held: a small model, solved far better in the time than the whole division at once.
            # No unit with a slot to fill (the schedule's already full): the phase is still solved once, whole.
            groups: list[Optional[UUID]] = [None] if phase in DIVISION_PHASES else (self.generated_unit_ids() or [None])
            solved = False
            for index, unit_id in enumerate(groups):
                seconds = max(phase_deadline - time.monotonic(), 0.5) / (len(groups) - index)
                solver, status = self.run(phase, objective, seconds, self.held_except(unit_id, best))
                if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                    if best is None and status == cp_model.INFEASIBLE:
                        raise OnCallNoScheduleError("No on-call schedule keeps the rules")
                    if best is None:
                        raise OnCallSolverError(f"No on-call schedule found ({solver.StatusName(status)})")
                    is_optimal = False
                    if phase not in skipped:
                        skipped.append(phase)
                    continue
                best = solver
                solved = True
                is_optimal = is_optimal and status == cp_model.OPTIMAL
                self.hint(best)
            # The next phases keep this one's result (an earlier phase's solver doesn't know this one's variables).
            if solved:
                self.model.Add(objective <= best.Value(objective))
        if best is None:
            # Nothing to optimize in any phase: still solved once, for the (fixed) schedule.
            best, status = self.run(Phase.REQUIRED, 0, max(deadline - time.monotonic(), 1.0), {})
            if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                raise OnCallSolverError(f"No on-call schedule found ({best.StatusName(status)})")
        result = self.result(best, is_optimal=is_optimal)
        result.skipped_phases = skipped
        return result

    def generated_unit_ids(self) -> list[Optional[UUID]]:
        return sorted({self.residents[resident_id].unit_id for resident_id, _ in self.assign}, key=str)

    def held_except(self, unit_id: Optional[UUID], solver: Optional[cp_model.CpSolver]) -> dict[int, int]:
        """Every other unit's residents' assignments as `solver` has them: variable index -> value."""
        if unit_id is None or solver is None:
            return {}
        return {
            var.Index(): int(solver.BooleanValue(var))
            for (resident_id, _), var in self.assign.items()
            if self.residents[resident_id].unit_id != unit_id
        }

    def run(
        self, phase: Phase, objective: cp_model.LinearExpr, seconds: float, held: dict[int, int],
    ) -> tuple[cp_model.CpSolver, int]:
        """Solves the model, with the `held` variables fixed (on a copy, so presolve drops them)."""
        model = self.model
        if held:
            model = self.model.Clone()
            for index, value in held.items():
                model.Add(model.GetIntVarFromProtoIndex(index) == value)
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = seconds
        solver.parameters.num_search_workers = solver_workers()
        solver.parameters.random_seed = 0
        started = time.monotonic()
        status = solver.Solve(model)
        found = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
        logger.debug(
            "On-call solver phase %s%s: %s, objective=%s, bound=%s, %.1fs", phase.name, " (one unit)" if held else "",
            solver.StatusName(status), solver.Value(objective) if found else None, solver.BestObjectiveBound(),
            time.monotonic() - started,
        )
        return solver, status

    def hint(self, solver: cp_model.CpSolver) -> None:
        """The next solves start from `solver`'s schedule."""
        self.model.ClearHints()
        for index in range(len(self.model.Proto().variables)):
            var = self.model.GetIntVarFromProtoIndex(index)
            self.model.AddHint(var, solver.Value(var))

    def result(self, solver: cp_model.CpSolver, is_optimal: bool) -> SolverResult:
        value = lambda expr: expr if isinstance(expr, int) else int(solver.Value(expr))  # noqa: E731
        result = SolverResult(is_optimal=is_optimal)
        for (resident_id, index), var in self.assign.items():
            if not solver.BooleanValue(var):
                continue
            slot, resident = self.data.slots[index], self.residents[resident_id]
            result.shifts.append(ProposedShift(resident_id, resident.unit_id, slot.date, slot.station_id))
            if self.preference(resident, slot.date) == PREFER_NOT:
                result.prefer_not_shifts.append(ResidentDay(resident_id, resident.unit_id, slot.date))
        for index, shortage in self.slot_shortages:
            missing = value(shortage)
            if missing > 0:
                result.unfilled_slots.append(UnfilledSlot(self.data.slots[index], missing))
        result.unhonored_wants = self.unhonored_wants(value)
        result.wants_without_slot = [
            entry for entry in result.unhonored_wants if not self.day_vars.get((entry.resident_id, entry.date))
        ]
        result.sandwich_days = [
            ResidentDay(resident.id, resident.unit_id, middle)
            for resident, middle, var in self.sandwich_vars
            if solver.BooleanValue(var) and value(self.on_call(resident.id, middle - timedelta(days=1)))
            and value(self.on_call(resident.id, middle + timedelta(days=1)))
        ]
        for rule, day, present, required, absent in self.staffing_terms:
            missing_for_on_call = value(absent)
            available = present - missing_for_on_call
            if missing_for_on_call > 0 and available < required:
                result.shortages.append(Shortage(rule.unit_id, rule.is_nurtured, day, available, required))
        result.shifts.sort(key=lambda shift: (shift.date, shift.station_id))
        result.idle_residents = self.idle_residents()
        result.shift_count_misses = self.shift_count_misses(value)
        return result

    def shift_count_misses(self, value) -> list[ShiftCountMiss]:
        """Those whose preferred number of shifts was weighed and not given (the ignored ones aren't misses)."""
        misses = []
        for resident_id, preferred in self.preferred_counts().items():
            resident = self.residents[resident_id]
            given = sum(value(self.on_call(resident_id, day)) for day in self.data.days)
            if given != preferred:
                misses.append(ShiftCountMiss(resident_id, resident.unit_id, preferred, given))
        return misses

    def idle_residents(self) -> list[IdleResident]:
        """The generated units' residents (external physicians aside) no slot could go to, and why."""
        with_slots = {resident_id for resident_id, _ in self.assign}
        idle = []
        for resident in self.data.residents:
            if not resident.is_generated or resident.is_external or resident.id in with_slots:
                continue
            eligible = any(
                self.is_slot_unit(resident, slot) and resident.can_be_given(slot.station_id)
                for slot in self.data.slots
            )
            reason = IdleReason.NO_OPEN_DAY if eligible else IdleReason.NO_ELIGIBLE_STATION
            idle.append(IdleResident(resident.id, resident.unit_id, reason))
        return idle

    def unhonored_wants(self, value) -> list[ResidentDay]:
        unhonored = []
        for resident in self.data.residents:
            if not resident.is_generated:
                continue
            for day, preference in sorted(resident.preferences.items()):
                if preference >= PREFER and day in self.month_days and not value(self.honoring(resident, day)):
                    unhonored.append(ResidentDay(resident.id, resident.unit_id, day))
        return unhonored


def weekend_days(days: Iterable[date], special_types: dict[date, str]) -> frozenset[date]:
    """The days counting as weekend shifts: Fridays and Saturdays, holidays and holiday eves."""
    friday, saturday = 4, 5
    return frozenset(
        day for day in days
        if day.weekday() in (friday, saturday) or special_types.get(day) in ("sabbatical", "partial_day")
    )
