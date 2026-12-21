"""Who could take a single on-call slot — an empty one, or one its resident leaves or was taken off — moving as few of the
current shifts as possible. Built on the generator's model (on_call_solver), so its hard rules and goals are the same;
here the unit's current shifts may move too. Pure: no database, no request objects.

Each option has a different resident taking the slot, so the options are real alternatives. The slot is always filled
and no other is left empty. In order:
1. Same day: someone on call that day at another station moves over, and their place goes to the one leaving the slot
   (the two trade stations: no one's days change), else to someone who can't take the slot themselves.
2. Someone not on call that day takes it: directly, else by giving up a shift on another day, which a second resident —
   possibly the one leaving the slot — takes.
When someone is replaced, swaps with them come first (the same day's, then other days'): they get the taker's shift in
return, so no one's total changes.
Within each, the fewest changes come first, then the generator's goals: wants, nurtured units' minimums, sandwiches, "turns"
stations, weekends, totals, "prefer not" days and spread. But right after the sandwiches, whoever keeps their weekend
count comes first: a swap that changes no one's is better than one that evens them out.

Options that add a sandwich come last, whatever their kind, and only when there are few others: a resident with one
shift more, where that's fair, is better than a swap with a sandwich.

An option must also be fair, in the month's shifts and in its weekend ones (see add_fairness): no one takes them over
from someone who had fewer. Fewer options are better than unfair ones; those are offered only when there's no other.
"""
import logging
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from enum import Enum
from typing import Optional
from uuid import UUID

from ortools.sat.python import cp_model

from app.services.on_call_solver import (
    PREFER,
    PREFER_NOT,
    OnCallModel,
    OnCallNoScheduleError,
    Phase,
    ProposedShift,
    ResidentDay,
    SolverInput,
    SolverResident,
    SolverSlot,
)

logger = logging.getLogger(__name__)

DEFAULT_MAX_OPTIONS = 5
# Of them, at most this many same-day ones: the one leaving may not be able to be on call that day at all, so there are
# always other days' options too.
MAX_SAME_DAY_OPTIONS = 3
# And when someone is replaced, at most this many but the last kind: a plain replacement is always offered too.
MAX_OPTIONS_BEFORE_PLAIN = 4
# Options that add a sandwich come after all the others, and only until there are this many.
MAX_OPTIONS_WITH_SANDWICHES = 3
# When no option is fair, at most this many of the others.
MAX_UNFAIR_OPTIONS = 2
# New assignments in an option, the slot's included: 1 = a direct replacement, 2 = also a swap or a two-step move.
DEFAULT_MAX_ASSIGNMENTS = 2
# Above anything the goals of Phase.REQUIRED can gain from one more change.
CHANGE_WEIGHT = 10_000_000
# Phase.TURNS: a weekend shift more or less for someone, above anything that phase's balance can gain.
WEEKEND_COUNT_CHANGE_WEIGHT = 10_000
OPTION_TIME_LIMIT_SECONDS = 4.0
TOTAL_TIME_LIMIT_SECONDS = 12.0


class Taker(Enum):
    """Who takes the slot."""
    ON_CALL_THAT_DAY = "on_call_that_day"  # at another station
    NOT_ON_CALL_THAT_DAY = "not_on_call_that_day"


@dataclass
class ReplacementInput:
    """`base`: the residents who may be moved (`is_generated`: the slot's unit's), and the days each resident is on call
    outside `current_shifts` (the previous month's last days). `current_shifts`: the month's, of every unit, without the
    one left; those in `movable_shifts` may change hands. `leaving_resident_id`: who is replaced: leaving the slot, or already
    taken off that day. They may still take another station that day, unless it's a "can't" day for them."""
    base: SolverInput
    slot: SolverSlot
    current_shifts: list[ProposedShift]
    movable_shifts: frozenset[ProposedShift]
    leaving_resident_id: Optional[UUID] = None
    max_options: int = DEFAULT_MAX_OPTIONS
    max_assignments: int = DEFAULT_MAX_ASSIGNMENTS


@dataclass(frozen=True)
class ResidentLoad:
    """A resident's shifts in the month before and after an option (a left shift counts before)."""
    resident_id: UUID
    unit_id: UUID
    shifts_before: int
    shifts_after: int
    weekend_shifts_before: int
    weekend_shifts_after: int


@dataclass
class ReplacementOption:
    # The slot's new resident comes first.
    assigned: list[ProposedShift]
    # The current shifts given up for it — but the left one, which every option takes off.
    unassigned: list[ProposedShift]
    loads: list[ResidentLoad] = field(default_factory=list)
    prefer_not_shifts: list[ResidentDay] = field(default_factory=list)
    lost_wants: list[ResidentDay] = field(default_factory=list)
    # The middle day off of each sandwich the option adds.
    sandwich_days: list[ResidentDay] = field(default_factory=list)


def find_replacements(data: ReplacementInput) -> list[ReplacementOption]:
    """Up to `max_options` options, best first; empty when no one can take the slot. Raises OnCallSolverError when time
    ran out before finding the first."""
    deadline = time.monotonic() + TOTAL_TIME_LIMIT_SECONDS
    movable = _freely_movable(data)
    options: list[ReplacementOption] = []
    # Whether an option must be fair and add no sandwich, and how many options by then.
    for is_fair, can_add_sandwiches, limit in (
        (True, False, data.max_options),
        (True, True, MAX_OPTIONS_WITH_SANDWICHES),
        (False, False, MAX_UNFAIR_OPTIONS),
        (False, True, MAX_UNFAIR_OPTIONS),
    ):
        if options and not is_fair:
            break
        _add_options(data, movable, options, min(limit, data.max_options), is_fair, can_add_sandwiches, deadline)
    return options


def _add_options(
    data: ReplacementInput, movable: frozenset[ProposedShift], options: list[ReplacementOption], max_options: int,
    is_fair: bool, can_add_sandwiches: bool, deadline: float,
) -> None:
    """Adds options, best first, each with someone else taking the slot, until there are `max_options`."""
    excluded = {option.assigned[0].resident_id for option in options}
    # Who takes the slot, whether the replaced resident gets their shift in return, and how many options by then.
    steps = [
        (Taker.ON_CALL_THAT_DAY, False, MAX_SAME_DAY_OPTIONS),
        (Taker.NOT_ON_CALL_THAT_DAY, False, max_options),
    ]
    if data.leaving_resident_id is not None:
        steps = [
            (Taker.ON_CALL_THAT_DAY, True, MAX_SAME_DAY_OPTIONS),
            (Taker.NOT_ON_CALL_THAT_DAY, True, MAX_OPTIONS_BEFORE_PLAIN),
            (Taker.ON_CALL_THAT_DAY, False, MAX_OPTIONS_BEFORE_PLAIN),
            (Taker.NOT_ON_CALL_THAT_DAY, False, max_options),
        ]
    for taker, is_swap, limit in steps:
        while len(options) < min(limit, max_options):
            time_left = deadline - time.monotonic()
            if options and time_left <= 0:
                return
            time_limit = min(OPTION_TIME_LIMIT_SECONDS, max(time_left, 1.0))
            try:
                result = _ReplacementModel(
                    data, movable, taker, is_swap, is_fair, can_add_sandwiches, frozenset(excluded), time_limit,
                ).solve()
            except OnCallNoScheduleError:
                break
            option = _to_option(data, movable, result.shifts)
            options.append(option)
            excluded.add(option.assigned[0].resident_id)


def _freely_movable(data: ReplacementInput) -> frozenset[ProposedShift]:
    """The movable shifts that keep the hard rules as they are. One that doesn't (two days in a row, or twice a day, set
    by hand) stays put: the model has no schedule with it. So do the slot's station's other residents that day."""
    days_of: dict[UUID, Counter[date]] = defaultdict(Counter)
    for resident_id, days in data.base.on_call_days.items():
        days_of[resident_id].update(days)
    for shift in data.current_shifts:
        days_of[shift.resident_id][shift.date] += 1
    movers = {resident.id for resident in data.base.residents if resident.is_generated}

    def keeps_rules(shift: ProposedShift) -> bool:
        days = days_of[shift.resident_id]
        one_day = timedelta(days=1)
        return days[shift.date] == 1 and not days[shift.date - one_day] and not days[shift.date + one_day]

    return frozenset(
        shift for shift in data.movable_shifts
        if shift.resident_id in movers and shift.unit_id == data.slot.unit_id and keeps_rules(shift)
        and (shift.date, shift.station_id) != (data.slot.date, data.slot.station_id)
    )


class _ReplacementModel(OnCallModel):
    """The generator's model over the slot and the movable shifts' slots, all of which must be filled."""

    # The turn units don't change (a shift moves within its unit), and the last goals are about a whole month's schedule.
    phases = (Phase.REQUIRED, Phase.TURNS, Phase.WEEKENDS, Phase.TOTALS, Phase.PREFER_NOT, Phase.SPREAD)

    def __init__(
        self, data: ReplacementInput, movable: frozenset[ProposedShift], taker: Taker, is_swap: bool,
        is_fair: bool, can_add_sandwiches: bool, excluded: frozenset[UUID], time_limit: float,
    ):
        self.taker = taker
        self.is_swap = is_swap
        self.is_fair = is_fair
        self.can_add_sandwiches = can_add_sandwiches
        self.on_call_that_day = {shift.resident_id for shift in movable if shift.date == data.slot.date}
        self.slot = data.slot
        self.leaving_resident_id = data.leaving_resident_id
        self.excluded = excluded
        self.max_assignments = data.max_assignments
        # Who holds each movable slot now.
        self.holders: dict[tuple[date, int], set[UUID]] = defaultdict(set)
        for shift in movable:
            self.holders[(shift.date, shift.station_id)].add(shift.resident_id)
        # Each resident's days on call this month, before: the one leaving's is the slot's too.
        self.days_before: dict[UUID, set[date]] = defaultdict(set)
        for shift in data.current_shifts:
            self.days_before[shift.resident_id].add(shift.date)
        if data.leaving_resident_id is not None:
            self.days_before[data.leaving_resident_id].add(data.slot.date)
        on_call_days = {resident_id: set(days) for resident_id, days in data.base.on_call_days.items()}
        fixed = [shift for shift in data.current_shifts if shift not in movable]
        for shift in fixed:
            on_call_days.setdefault(shift.resident_id, set()).add(shift.date)
        super().__init__(replace(
            data.base,
            slots=[
                data.slot,
                *(
                    SolverSlot(day, station_id, data.slot.unit_id, None, len(holders))
                    for (day, station_id), holders in sorted(self.holders.items())
                ),
            ],
            on_call_days=on_call_days,
            fixed_turns_shifts=[shift for shift in fixed if shift.station_id in data.base.turns_station_ids],
            fixed_station_ids={(shift.resident_id, shift.date): shift.station_id for shift in fixed},
            time_limit_seconds=time_limit,
        ))

    def is_holder(self, resident_id: UUID, slot: SolverSlot) -> bool:
        return slot is not self.slot and resident_id in self.holders[(slot.date, slot.station_id)]

    def can_take(self, resident: SolverResident, slot: SolverSlot) -> bool:
        # A current shift may stay as it is, even against a constraint: the admin chose it.
        if self.is_holder(resident.id, slot):
            return True
        if slot is self.slot:
            is_on_call_that_day = resident.id in self.on_call_that_day
            return (
                resident.id not in self.excluded
                and is_on_call_that_day == (self.taker is Taker.ON_CALL_THAT_DAY)
                and self.could_take_slot(resident)
            )
        # Filling in for someone who moves to the slot is pointless for whoever could just take it.
        if self.taker is Taker.ON_CALL_THAT_DAY and slot.date == self.slot.date and self.could_take_slot(resident):
            return False
        return super().can_take(resident, slot)

    def could_take_slot(self, resident: SolverResident) -> bool:
        return resident.id != self.leaving_resident_id and super().can_take(resident, self.slot)

    def add_slots(self) -> None:
        super().add_slots()
        for _, shortage in self.slot_shortages:
            self.model.Add(shortage == 0)
        new = [
            (resident_id, self.data.slots[index].date, var) for (resident_id, index), var in self.assign.items()
            if not self.is_holder(resident_id, self.data.slots[index])
        ]
        self.model.Add(sum(var for _, _, var in new) <= self.max_assignments)
        new_of: dict[UUID, list[cp_model.IntVar]] = defaultdict(list)
        for resident_id, _, var in new:
            new_of[resident_id].append(var)
        # Whoever gives up a shift takes another for it: no one just loses theirs.
        for (resident_id, index), var in self.assign.items():
            if self.is_holder(resident_id, self.data.slots[index]):
                self.model.Add(1 - var <= sum(new_of[resident_id]))
        if self.leaving_resident_id is not None:
            self.model.Add(sum(new_of[self.leaving_resident_id]) == int(self.is_swap))
        for resident_id, day, var in new:
            # Moving between stations on a day one is on call anyway is a smaller change than another day on call.
            was_on_call = day == self.slot.date and (
                resident_id in self.on_call_that_day or resident_id == self.leaving_resident_id
            )
            self.penalize(Phase.REQUIRED, (1 if was_on_call else 2) * CHANGE_WEIGHT * var)
        self.add_weekend_count_changes()
        if self.is_fair:
            self.add_fairness(self.data.days)
            self.add_fairness(sorted(self.data.weekend_days & self.month_days))

    def add_sandwiches(self) -> None:
        super().add_sandwiches()
        if self.can_add_sandwiches:
            return
        for resident, middle_day, sandwich in self.sandwich_vars:
            # The previous month's days included.
            days = self.days_before[resident.id] | self.data.on_call_days.get(resident.id, set())
            if middle_day not in _sandwiches(days):
                self.model.Add(sandwich == 0)

    def add_weekend_count_changes(self) -> None:
        """Each resident's weekend shifts stay as many as they were, where they can. Totals need no such goal: how many
        of them change is set by the kind of option."""
        weekend_days = self.data.weekend_days & self.month_days
        for resident in self.data.residents:
            before = len(self.days_before[resident.id] & weekend_days)
            after = sum(self.on_call(resident.id, day) for day in sorted(weekend_days))
            if isinstance(after, int):
                continue
            change = self.model.NewIntVar(0, len(weekend_days), f"weekend_change_{resident.id}")
            self.model.Add(change >= after - before)
            self.model.Add(change >= before - after)
            self.penalize(Phase.TURNS, WEEKEND_COUNT_CHANGE_WEIGHT * change)

    def add_fairness(self, days: list[date]) -> None:
        """Shifts on `days` (the month's, or its weekends') don't go to whoever is too busy with them already, as the
        admin sees them: this month's only, unlike the goals. External physicians can take any."""
        members = [
            resident for resident in self.data.residents
            if resident.is_generated and resident.unit_id == self.slot.unit_id
            and (not resident.is_external or resident.id == self.leaving_resident_id)
        ]
        before = {resident.id: len(self.days_before[resident.id] & set(days)) for resident in members}
        after = {resident.id: sum(self.on_call(resident.id, day) for day in days) for resident in members}
        if self.leaving_resident_id in before:
            # Handed from one to another: no less even than it was. The sum of squares, each shift of a resident's a step
            # (1 + 3 + 5...): the lowest steps are the cheapest, so they're the ones used.
            squares = []
            for resident in members:
                steps = [
                    self.model.NewBoolVar(f"fair_{len(days)}_{resident.id}_{k}")
                    for k in range(1, before[resident.id] + self.max_assignments + 1)
                ]
                self.model.Add(sum(steps) == after[resident.id])
                squares += [(2 * k - 1) * step for k, step in enumerate(steps, start=1)]
            self.model.Add(sum(squares) <= sum(count * count for count in before.values()))
        elif before:
            # One more than there was: no one gets more than the busiest has, unless all have about the same.
            most = max(max(before.values()), min(before.values()) + 1)
            for resident in members:
                self.model.Add(after[resident.id] <= max(most, before[resident.id]))


def _to_option(
    data: ReplacementInput, movable: frozenset[ProposedShift], shifts: list[ProposedShift],
) -> ReplacementOption:
    after = set(shifts)
    slot_key = (data.slot.date, data.slot.station_id)
    option = ReplacementOption(
        assigned=sorted(after - movable, key=lambda shift: ((shift.date, shift.station_id) != slot_key, shift.date)),
        unassigned=sorted(movable - after, key=lambda shift: shift.date),
    )
    _add_effects(data, option)
    return option


def _add_effects(data: ReplacementInput, option: ReplacementOption) -> None:
    """What the option does to each resident it touches, for the admin to weigh."""
    residents = {resident.id: resident for resident in data.base.residents}
    touched = [shift.resident_id for shift in option.assigned]
    if data.leaving_resident_id is not None:
        touched.append(data.leaving_resident_id)
    for resident_id in dict.fromkeys(touched):
        resident = residents.get(resident_id)
        if resident is None:
            continue
        before = {shift.date for shift in data.current_shifts if shift.resident_id == resident_id}
        if resident_id == data.leaving_resident_id:
            before.add(data.slot.date)
        gained = {shift.date for shift in option.assigned if shift.resident_id == resident_id}
        lost = {shift.date for shift in option.unassigned if shift.resident_id == resident_id}
        if resident_id == data.leaving_resident_id:
            lost.add(data.slot.date)
        after = (before - lost) | gained
        option.loads.append(ResidentLoad(
            resident_id, resident.unit_id, len(before), len(after),
            len(before & data.base.weekend_days), len(after & data.base.weekend_days),
        ))

        def entries(days: set[date]) -> list[ResidentDay]:
            return [ResidentDay(resident_id, resident.unit_id, day) for day in sorted(days)]

        previous = data.base.on_call_days.get(resident_id, set())
        option.prefer_not_shifts += entries({day for day in gained - before if resident.preferences.get(day) == PREFER_NOT})
        option.lost_wants += entries({day for day in lost - gained if resident.preferences.get(day, 0) >= PREFER})
        option.sandwich_days += entries(_sandwiches(previous | after) - _sandwiches(previous | before))


def _sandwiches(days: set[date]) -> set[date]:
    """The days off between two on-call days."""
    return {day + timedelta(days=1) for day in days if day + timedelta(days=2) in days and day + timedelta(days=1) not in days}
