from dataclasses import dataclass, replace
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Optional
from uuid import UUID, uuid4

import pytest
from ortools.sat.python import cp_model

from app.models.models import RecurrenceType, SpecialDateType, StationAssigneeType
from app.repositories.on_call_generation_repository import GenerationStaffMember, GenerationUnit
from app.schemas.schemas import (
    OnCallGenerationRequest,
)
from app.services.on_call_generation_service import (
    OnCallGenerationError,
    OnCallGenerationService,
    daily_minimum,
    is_active_in_month,
    is_in_department,
    is_rotational_minimum_day,
    required_daily_staff,
)
from app.services.on_call_solver import (
    OnCallModel,
    Phase,
    ProposedShift,
    SolverInput,
    SolverResident,
    SolverSlot,
    StaffingRule,
    solve,
    solver_time_limit_seconds,
    solver_workers,
    weekend_days,
)

UNIT = uuid4()
OTHER_UNIT = uuid4()
STATION = 1
OTHER_STATION = 2
# December 2026 starts on a Tuesday.
DEC = [date(2026, 12, 1) + timedelta(days=offset) for offset in range(31)]


def resident(
    unit_id: UUID = UNIT, stations: frozenset[int] = frozenset({STATION}), preferences: Optional[dict[date, int]] = None,
    is_generated: bool = True, is_external: bool = False, previous_weekends: int = 0,
) -> SolverResident:
    return SolverResident(uuid4(), unit_id, is_external, is_generated, stations, preferences or {}, previous_weekends)


def slot(
    day: date, station_id: int = STATION, unit_id: UUID = UNIT, required: int = 1, priority_unit_id: Optional[UUID] = None,
    turn_unit_ids: frozenset[UUID] = frozenset(),
) -> SolverSlot:
    return SolverSlot(day, station_id, unit_id, priority_unit_id, required, turn_unit_ids)


def run(
    residents: list[SolverResident], slots: list[SolverSlot], days: Optional[list[date]] = None,
    on_call_days: Optional[dict[UUID, set[date]]] = None, staffing: Optional[list[StaffingRule]] = None,
    shift_length_hours: int = 24,
    turns_station_ids: frozenset[int] = frozenset(), fixed_turns_shifts: Optional[list[ProposedShift]] = None,
    rotation_groups: Optional[list[frozenset[UUID]]] = None,
):
    days = days or DEC
    return solve(SolverInput(
        days=days,
        residents=residents,
        slots=slots,
        on_call_days=on_call_days or {},
        weekend_days=weekend_days(days, {}),
        staffing=staffing or [],
        shift_length_hours=shift_length_hours,
        turns_station_ids=turns_station_ids,
        fixed_turns_shifts=fixed_turns_shifts or [],
        rotation_groups=rotation_groups or [],
        time_limit_seconds=10,
    ))


def days_of(result, resident_id: UUID) -> list[date]:
    return sorted(shift.date for shift in result.shifts if shift.resident_id == resident_id)


# --- Hard rules ---

def test_fills_each_slot_only_with_an_eligible_resident() -> None:
    certified, uncertified = resident(), resident(stations=frozenset({OTHER_STATION}))
    result = run([certified, uncertified], [slot(DEC[0])], days=DEC[:3])
    assert [(s.resident_id, s.date, s.station_id) for s in result.shifts] == [(certified.id, DEC[0], STATION)]
    assert result.unfilled_slots == []


def test_never_on_a_cant_day_and_reports_what_stays_unfilled() -> None:
    only = resident(preferences={DEC[0]: -2})
    result = run([only], [slot(DEC[0], required=2)], days=DEC[:3])
    assert result.shifts == []
    assert [(entry.slot.date, entry.missing) for entry in result.unfilled_slots] == [(DEC[0], 2)]


def test_never_two_days_in_a_row_even_across_the_month_boundary() -> None:
    a, b = resident(), resident()
    november_30 = DEC[0] - timedelta(days=1)
    result = run([a, b], [slot(day) for day in DEC[:4]], days=DEC[:4], on_call_days={a.id: {november_30}})
    assert DEC[0] not in days_of(result, a.id)
    for resident_id in (a.id, b.id):
        taken = days_of(result, resident_id)
        assert all((later - earlier).days > 1 for earlier, later in zip(taken, taken[1:]))
    assert result.unfilled_slots == []


def test_only_the_slots_unit_populates_it_unless_its_priority_unit_asks_for_the_day() -> None:
    own, other, priority_requester = resident(), resident(unit_id=OTHER_UNIT), resident(unit_id=OTHER_UNIT, preferences={DEC[1]: 2})
    result = run(
        [own, other, priority_requester],
        [slot(DEC[0], priority_unit_id=OTHER_UNIT), slot(DEC[1], priority_unit_id=OTHER_UNIT)],
        days=DEC[:3],
    )
    assert days_of(result, own.id) == [DEC[0]]
    assert days_of(result, other.id) == []
    assert days_of(result, priority_requester.id) == [DEC[1]]


def test_tells_a_want_with_no_slot_to_take_from_one_lost_to_a_conflict() -> None:
    """Dec 1 is another unit's turn at the station; Dec 3 is wanted by both residents."""
    wants, rival = resident(preferences={DEC[0]: 2, DEC[2]: 2}), resident(preferences={DEC[2]: 2})
    result = run([wants, rival], [slot(DEC[0], unit_id=OTHER_UNIT), slot(DEC[2])], days=DEC[:3])
    assert len(result.unhonored_wants) == 2
    assert [(entry.resident_id, entry.date) for entry in result.wants_without_slot] == [(wants.id, DEC[0])]


def test_reports_residents_no_shift_could_go_to_and_why() -> None:
    uncertified = resident(stations=frozenset({OTHER_STATION}))
    always_cant = resident(preferences={DEC[0]: -2, DEC[1]: -2})
    taking, external = resident(), resident(stations=frozenset(), is_external=True)
    result = run([uncertified, always_cant, taking, external], [slot(DEC[0]), slot(DEC[1])], days=DEC[:2])
    assert {(entry.resident_id, entry.reason.value) for entry in result.idle_residents} == {
        (uncertified.id, "no_eligible_station"),
        (always_cant.id, "no_open_day"),
    }


def test_residents_of_units_not_generated_keep_only_their_current_shifts() -> None:
    kept = resident(is_generated=False)
    result = run([kept], [slot(DEC[0])], days=DEC[:3])
    assert result.shifts == []


def test_an_already_full_schedule_proposes_nothing() -> None:
    """No slot left to fill: the later phases have no unit to solve, but still return a result."""
    on_call = resident()
    result = run([on_call, resident()], [], days=DEC[:7], on_call_days={on_call.id: {DEC[2]}})
    assert result.shifts == []
    assert result.unfilled_slots == []


def test_nothing_to_generate_proposes_nothing() -> None:
    result = run([], [], days=DEC[:3])
    assert result.shifts == []


# --- Wants and goals ---

def test_wants_are_honored_and_prefer_not_days_avoided() -> None:
    wants, prefers_not, can = resident(preferences={DEC[2]: 2}), resident(preferences={DEC[0]: -1}), resident()
    result = run([wants, prefers_not, can], [slot(DEC[0]), slot(DEC[2])], days=DEC[:4])
    assert days_of(result, wants.id) == [DEC[2]]
    assert days_of(result, can.id) == [DEC[0]]
    assert result.unhonored_wants == [] and result.prefer_not_shifts == []


def test_fair_totals_come_before_a_prefer_not_day() -> None:
    busy, prefers_not = resident(), resident(preferences={DEC[3]: -1})
    result = run([busy, prefers_not], [slot(DEC[3])], days=DEC[:5], on_call_days={busy.id: {DEC[0]}})
    assert days_of(result, prefers_not.id) == [DEC[3]]
    assert len(result.prefer_not_shifts) == 1


def test_a_prefer_not_day_is_avoided_before_shifts_are_spread() -> None:
    # The 9th: 8 days after the first's shift, but "prefer not"; 3 days after the other's — close, but fine.
    prefers_not, other = resident(preferences={DEC[8]: -1}), resident()
    result = run(
        [prefers_not, other], [slot(DEC[8])], days=DEC[:10], on_call_days={prefers_not.id: {DEC[0]}, other.id: {DEC[5]}},
    )
    assert days_of(result, other.id) == [DEC[8]]
    assert result.prefer_not_shifts == []


def test_a_days_on_call_residents_come_from_different_rotations() -> None:
    both = frozenset({STATION, OTHER_STATION})
    nicu, department = [resident(stations=both) for _ in range(2)], [resident(stations=both) for _ in range(2)]
    result = run(
        nicu + department, [slot(DEC[1]), slot(DEC[1], station_id=OTHER_STATION)], days=DEC[:3],
        rotation_groups=[frozenset(r.id for r in nicu), frozenset(r.id for r in department)],
        shift_length_hours=21,
    )
    on_call = {shift.resident_id for shift in result.shifts}
    assert len(on_call & {r.id for r in nicu}) == 1
    assert len(on_call & {r.id for r in department}) == 1


def test_a_rotations_share_of_a_days_on_call_residents_is_by_its_size() -> None:
    stations = frozenset(range(1, 5))
    small, large = [resident(stations=stations) for _ in range(2)], [resident(stations=stations) for _ in range(8)]
    result = run(
        small + large, [slot(DEC[1], station_id=station) for station in stations], days=DEC[:3],
        rotation_groups=[frozenset(r.id for r in small), frozenset(r.id for r in large)],
    )
    on_call = {shift.resident_id for shift in result.shifts}
    assert len(on_call & {r.id for r in small}) == 1
    assert len(on_call & {r.id for r in large}) == 3


def test_a_want_blocked_by_a_hard_rule_is_reported() -> None:
    """Only they can fill Dec 1: never two days in a row, so they can't have Dec 2, which they want."""
    wants, other = resident(preferences={DEC[1]: 2}), resident(preferences={DEC[0]: -2})
    result = run([wants, other], [slot(DEC[0]), slot(DEC[1])], days=DEC[:3])
    assert days_of(result, wants.id) == [DEC[0]]
    assert [(entry.resident_id, entry.date) for entry in result.unhonored_wants] == [(wants.id, DEC[1])]


def test_shifts_are_spread_evenly_and_stations_varied() -> None:
    team = [resident(stations=frozenset({STATION, OTHER_STATION})) for _ in range(3)]
    slots = [slot(day, station) for day in DEC[:12] for station in (STATION, OTHER_STATION)]
    result = run(team, slots, days=DEC[:12])
    counts = [len(days_of(result, member.id)) for member in team]
    assert sum(counts) == 24 - sum(entry.missing for entry in result.unfilled_slots)
    assert max(counts) - min(counts) <= 1
    for member in team:
        stations = [shift.station_id for shift in result.shifts if shift.resident_id == member.id]
        assert abs(stations.count(STATION) - stations.count(OTHER_STATION)) <= 1


def station_counts(result, members: list[SolverResident], station_id: int) -> list[int]:
    return [
        sum(1 for shift in result.shifts if shift.resident_id == member.id and shift.station_id == station_id)
        for member in members
    ]


def test_a_turns_stations_days_are_even_among_the_residents_who_can_take_it() -> None:
    both = [resident(stations=frozenset({STATION, OTHER_STATION})) for _ in range(3)]
    plain = [resident(stations=frozenset({OTHER_STATION})) for _ in range(3)]
    slots = [slot(day) for day in DEC[::2]] + [slot(day, OTHER_STATION) for day in DEC]
    result = run([*both, *plain], slots, turns_station_ids=frozenset({STATION}))
    assert result.unfilled_slots == []
    turns = station_counts(result, both, STATION)
    assert sum(turns) == 16
    assert max(turns) - min(turns) <= 1
    totals = [len(days_of(result, member.id)) for member in (*both, *plain)]
    assert max(totals) - min(totals) <= 1


def test_a_turns_stations_balance_counts_the_current_shifts_in_it() -> None:
    ahead, behind = resident(stations=frozenset({STATION, OTHER_STATION})), resident(stations=frozenset({STATION, OTHER_STATION}))
    plain = [resident(stations=frozenset({OTHER_STATION})) for _ in range(2)]
    days = DEC[:20]
    slots = [slot(day) for day in days[::2]] + [slot(day, OTHER_STATION) for day in days]
    result = run(
        [ahead, behind, *plain], slots, days=days, turns_station_ids=frozenset({STATION}),
        fixed_turns_shifts=[ProposedShift(ahead.id, UNIT, day, STATION) for day in DEC[20:28:2]],
    )
    new_ahead, new_behind = station_counts(result, [ahead, behind], STATION)
    assert new_ahead + new_behind == 10
    assert abs((new_ahead + 4) - new_behind) <= 1


PRIORITY_UNIT = uuid4()
TURN_UNITS = frozenset({UNIT, OTHER_UNIT})


def turns_slot(day: date) -> SolverSlot:
    return slot(day, unit_id=UNIT, priority_unit_id=PRIORITY_UNIT, turn_unit_ids=TURN_UNITS)


def unit_days(result, unit_id: UUID, station_id: int = STATION) -> list[date]:
    return sorted(shift.date for shift in result.shifts if shift.unit_id == unit_id and shift.station_id == station_id)


def test_a_priority_units_wants_in_its_turns_station_come_first_then_the_turns_go_by_unit_size() -> None:
    days = DEC[:28]
    asked = [days[3], days[10], days[17]]
    nicu = [resident(unit_id=PRIORITY_UNIT, preferences={day: 2}) for day in asked]
    # The bigger unit's residents ask for the same days: the priority unit's still win them.
    big = [resident(preferences={day: 2 for day in asked}) for _ in range(6)]
    small = [resident(unit_id=OTHER_UNIT) for _ in range(3)]
    result = run([*nicu, *big, *small], [turns_slot(day) for day in days], days=days, turns_station_ids=frozenset({STATION}))
    assert result.unfilled_slots == []
    assert unit_days(result, PRIORITY_UNIT) == asked
    # The other 25 days, by how many residents of each turn unit can take them: 6 and 3.
    assert len(unit_days(result, UNIT)) in (16, 17)
    assert len(unit_days(result, OTHER_UNIT)) in (8, 9)


def test_turns_between_units_even_the_totals_of_the_residents_who_can_take_the_station() -> None:
    """Units of the same size, with 2 and 3 residents who can take it: 26 days are about 10 and 16, not 13 each."""
    days = DEC[:26]
    team = [resident(stations=frozenset({STATION, OTHER_STATION})) for _ in range(2)]
    team += [resident(stations=frozenset({OTHER_STATION})) for _ in range(6)]
    other = [resident(unit_id=OTHER_UNIT) for _ in range(3)]
    other += [resident(unit_id=OTHER_UNIT, stations=frozenset({OTHER_STATION})) for _ in range(5)]
    result = run([*team, *other], [turns_slot(day) for day in days], days=days, turns_station_ids=frozenset({STATION}))
    assert result.unfilled_slots == []
    takers = [*team[:2], *other[:3]]
    assert sorted(len(days_of(result, member.id)) for member in takers) == [5, 5, 5, 5, 6]


def test_turns_between_units_count_the_shifts_they_already_have() -> None:
    days = DEC[:20]
    team, other = [resident() for _ in range(4)], [resident(unit_id=OTHER_UNIT) for _ in range(4)]
    staffed = [ProposedShift(team[0].id, UNIT, day, STATION) for day in days[:4]]
    open_days = days[4:]
    result = run(
        [*team, *other], [turns_slot(day) for day in open_days], days=days, turns_station_ids=frozenset({STATION}),
        on_call_days={team[0].id: set(days[:4])}, fixed_turns_shifts=staffed,
    )
    # 20 days for 8 residents, one of whom already has 4: the 16 to give go to the other 7, 2 or 3 each.
    assert days_of(result, team[0].id) == []
    assert sorted(len(days_of(result, member.id)) for member in [*team[1:], *other]) == [2, 2, 2, 2, 2, 3, 3]


def test_turn_units_share_a_station_so_their_residents_totals_are_even() -> None:
    """The unit whose residents have fewer of their own slots to take gets more of the station they share."""
    days = DEC[:20]
    team = [resident(stations=frozenset({STATION, OTHER_STATION})) for _ in range(3)]
    other = [resident(unit_id=OTHER_UNIT, stations=frozenset({STATION, OTHER_STATION})) for _ in range(3)]
    # The other unit has its own station every day; this one, none.
    own = [slot(day, unit_id=OTHER_UNIT, station_id=OTHER_STATION) for day in days]
    result = run([*team, *other], [*[turns_slot(day) for day in days], *own], days=days, turns_station_ids=frozenset({STATION}))
    assert result.unfilled_slots == []
    # 40 shifts for 6: about 6 or 7 each, so this unit gets about 20 of the 20 shared days, not half of them.
    assert len(unit_days(result, UNIT)) >= 18
    assert max(len(days_of(result, member.id)) for member in [*team, *other]) - min(
        len(days_of(result, member.id)) for member in [*team, *other]) <= 1


def test_turn_units_sharing_keep_a_residents_preferred_number_of_shifts() -> None:
    days = DEC[:20]
    team = [replace(resident(), preferred_shift_count=6), resident(), resident()]
    other = [resident(unit_id=OTHER_UNIT) for _ in range(3)]
    result = run([*team, *other], [turns_slot(day) for day in days], days=days, turns_station_ids=frozenset({STATION}))
    assert len(days_of(result, team[0].id)) == 6
    assert result.shift_count_misses == []


def test_turn_units_take_turns_rather_than_days_in_a_row() -> None:
    days = DEC[:28]
    team, other = [resident() for _ in range(6)], [resident(unit_id=OTHER_UNIT) for _ in range(6)]
    staffed = [ProposedShift(team[0].id, UNIT, days[0], STATION)]
    result = run(
        [*team, *other], [turns_slot(day) for day in days[1:]], days=days, turns_station_ids=frozenset({STATION}),
        on_call_days={team[0].id: {days[0]}}, fixed_turns_shifts=staffed,
    )
    owner = {days[0]: UNIT, **{shift.date: shift.unit_id for shift in result.shifts}}
    assert all(owner[day] != owner[day + timedelta(days=1)] for day in days[:-1])


def test_a_turns_day_goes_to_a_single_unit() -> None:
    days = DEC[:10]
    team, other = [resident() for _ in range(4)], [resident(unit_id=OTHER_UNIT) for _ in range(4)]
    slots = [slot(day, required=2, turn_unit_ids=TURN_UNITS) for day in days]
    result = run([*team, *other], slots, days=days, turns_station_ids=frozenset({STATION}))
    assert result.unfilled_slots == []
    for day in days:
        assert len({shift.unit_id for shift in result.shifts if shift.date == day}) == 1


def test_every_resident_gets_their_share_even_when_it_costs_the_daily_schedule() -> None:
    """Home residents' shifts leave their unit's daily schedule short; rotating ones' don't. Still nobody is far off
    the others' count."""
    home, rotating = [resident() for _ in range(4)], [resident() for _ in range(4)]
    days = DEC[:24]
    rule = StaffingRule(UNIT, False, frozenset(r.id for r in home), {day: len(home) for day in days})
    result = run([*home, *rotating], [slot(day) for day in days], days=days, staffing=[rule])
    counts = [len(days_of(result, member.id)) for member in (*home, *rotating)]
    assert result.unfilled_slots == []
    assert max(counts) - min(counts) <= 2


def test_a_residents_share_follows_their_available_days() -> None:
    away = resident(preferences={day: -2 for day in DEC[:20]})
    team = [resident() for _ in range(3)]
    result = run([away, *team], [slot(day) for day in DEC[:28]], days=DEC[:28])
    # Available 8 of 28 days against the others' 28: a share of 28 × 8 / 92 ≈ 2.4 shifts.
    assert 2 <= len(days_of(result, away.id)) <= 3


def test_weekend_shifts_go_around_before_anyone_takes_a_second() -> None:
    team = [resident() for _ in range(6)]
    result = run(team, [slot(day) for day in DEC])
    weekend = weekend_days(DEC, {})
    counts = [sum(1 for day in days_of(result, member.id) if day in weekend) for member in team]
    # 8 weekend days (4 Fridays, 4 Saturdays) among 6 residents.
    assert sorted(counts) == [1, 1, 1, 1, 2, 2]


def test_a_want_comes_before_a_nurtured_units_rotational_minimum() -> None:
    """Dec 7 is a Monday: Dec 6's shift keeps its resident out of the nurtured unit that day."""
    wants, other = resident(preferences={DEC[5]: 2}), resident()
    rotational = [wants, resident()]
    rule = StaffingRule(OTHER_UNIT, True, frozenset(r.id for r in rotational), {DEC[6]: 2})
    result = run([*rotational, other], [slot(DEC[5])], days=DEC[4:8], staffing=[rule])
    assert days_of(result, wants.id) == [DEC[5]]
    assert result.unhonored_wants == []
    assert [(entry.is_nurtured, entry.available, entry.required) for entry in result.shortages] == [(True, 1, 2)]


def test_a_sandwich_is_avoided_before_a_prefer_not_day() -> None:
    """A works Dec 1 and Dec 5; B can't Dec 1–2, 4–5. Dec 3 goes to B, who prefers not to work it, rather than to A
    (Dec 1 / Dec 3 / Dec 5: two sandwiches)."""
    a = resident()
    b = resident(preferences={DEC[0]: -2, DEC[1]: -2, DEC[2]: -1, DEC[3]: -2, DEC[4]: -2})
    fixed = {a.id: {DEC[0], DEC[4]}}
    result = run([a, b], [slot(DEC[2])], days=DEC[:6], on_call_days=fixed)
    assert days_of(result, b.id) == [DEC[2]]
    assert result.sandwich_days == [] and len(result.prefer_not_shifts) == 1


def test_shifts_are_spread_over_the_month() -> None:
    team = [resident() for _ in range(6)]
    result = run(team, [slot(day) for day in DEC[:30]], days=DEC[:30])
    gaps = []
    for member in team:
        taken = days_of(result, member.id)
        assert len(taken) == 5
        gaps += [(later - earlier).days for earlier, later in zip(taken, taken[1:])]
    # 5 shifts each in 30 days: one every 6 days — but for the few moved to even out the 8 weekend days, which come first.
    assert min(gaps) >= 4
    assert gaps.count(6) >= 0.75 * len(gaps)


def test_a_division_sized_month_honors_every_want_it_can_without_sandwiches() -> None:
    """3 units of 12 residents with 2 stations each, every resident wanting 2 days no one else in their unit wants
    for that station. A slow first phase used to leave most of them unhonored, with sandwiches."""
    residents, slots = [], []
    for unit_index in range(3):
        unit_id = uuid4()
        for index in range(12):
            wanted = {DEC[(index * 5 + unit_index) % 31]: 2, DEC[(index * 5 + unit_index + 13) % 31]: 2}
            residents.append(resident(unit_id=unit_id, stations=frozenset({10 * unit_index, 10 * unit_index + 1}), preferences=wanted))
        slots += [slot(day, station, unit_id) for day in DEC for station in (10 * unit_index, 10 * unit_index + 1)]
    result = run(residents, slots)
    assert result.unfilled_slots == []
    assert result.unhonored_wants == []
    assert result.sandwich_days == []


def test_a_resident_away_most_of_the_month_gets_shifts_on_their_other_days_without_sandwiches() -> None:
    away = resident(preferences={day: -2 for day in DEC[:20]})
    team = [resident() for _ in range(3)]
    result = run([away, *team], [slot(day) for day in DEC], days=DEC)
    taken = days_of(result, away.id)
    # 31 shifts among 4: ~8 each, but Dec 21–31 hold at most 4 without a sandwich (every third day).
    assert len(taken) == 4
    assert all((later - earlier).days >= 3 for earlier, later in zip(taken, taken[1:]))
    assert not any(entry.resident_id == away.id for entry in result.sandwich_days)


def test_a_station_goes_to_whoever_can_cover_fewest_others() -> None:
    """OTHER_STATION's only resident would otherwise be as likely as the other one to take STATION's Dec 1."""
    versatile, single = resident(stations=frozenset({STATION, OTHER_STATION})), resident()
    result = run([versatile, single], [slot(DEC[0]), slot(DEC[3], OTHER_STATION)], days=DEC[:5])
    assert days_of(result, single.id) == [DEC[0]]
    assert days_of(result, versatile.id) == [DEC[3]]


def test_weekend_shifts_count_the_previous_months() -> None:
    busy_last_month, rested = resident(previous_weekends=3), resident(previous_weekends=0)
    friday, sunday = date(2026, 12, 4), date(2026, 12, 6)
    days = [friday + timedelta(days=offset) for offset in range(3)]
    result = run([busy_last_month, rested], [slot(friday)], days=days)
    assert days_of(result, rested.id) == [friday]
    assert sunday not in days_of(result, busy_last_month.id)


# --- Staffing ---

def test_a_nurtured_unit_keeps_its_rotational_minimum_the_day_after() -> None:
    rotational, home = [resident() for _ in range(3)], [resident() for _ in range(2)]
    rule = StaffingRule(OTHER_UNIT, True, frozenset(r.id for r in rotational), {DEC[1]: 2})
    result = run([*rotational, *home], [slot(DEC[0], required=2)], days=DEC[:2], staffing=[rule])
    on_call = {shift.resident_id for shift in result.shifts}
    assert len(on_call) == 2 and len(on_call & rule.resident_ids) <= 1
    assert result.shortages == []


def test_filling_a_station_comes_before_the_rotational_minimum_and_the_shortage_is_reported() -> None:
    rotational = [resident() for _ in range(3)]
    rule = StaffingRule(OTHER_UNIT, True, frozenset(r.id for r in rotational), {DEC[1]: 2})
    result = run(rotational, [slot(DEC[0], required=2)], days=DEC[:2], staffing=[rule])
    assert len(result.shifts) == 2 and result.unfilled_slots == []
    assert [(entry.is_nurtured, entry.available, entry.required) for entry in result.shortages] == [(True, 1, 2)]


def test_only_a_blocking_constraint_takes_a_resident_out_of_the_daily_schedule() -> None:
    """Of 4 home residents, 3 are needed on Dec 2. One can't be on call then but works the day; one is on vacation."""
    on_call, cant_on_call, other = resident(), resident(preferences={DEC[1]: -2}), resident()
    on_vacation = resident(preferences={DEC[0]: -2, DEC[1]: -2})
    home = [on_call, cant_on_call, on_vacation, other]
    rule = StaffingRule(UNIT, False, frozenset(r.id for r in home), {DEC[1]: 3})
    result = run(home, [slot(DEC[0])], days=DEC[:2], staffing=[rule], shift_length_hours=26)
    assert result.shortages == []

    away = StaffingRule(UNIT, False, rule.resident_ids, {DEC[1]: 3}, {DEC[1]: frozenset({on_vacation.id})})
    result = run(home, [slot(DEC[0])], days=DEC[:2], staffing=[away], shift_length_hours=26)
    assert [(entry.available, entry.required) for entry in result.shortages] == [(2, 3)]


def test_on_a_weekend_day_only_a_linked_stations_on_call_still_works_the_daily_schedule() -> None:
    """Dec 4 is a Friday: its on-call resident works their shift's linked station, if it's one of the unit's."""
    home = [resident() for _ in range(2)]
    friday = date(2026, 12, 4)

    def shortages(linked: frozenset[int]) -> list[tuple[int, int]]:
        rule = StaffingRule(UNIT, False, frozenset(r.id for r in home), {friday: 2}, {}, {friday: linked})
        result = run(home, [slot(friday)], days=[friday], staffing=[rule], shift_length_hours=21)
        return [(entry.available, entry.required) for entry in result.shortages]

    assert shortages(frozenset({STATION})) == []
    assert shortages(frozenset({OTHER_STATION})) == [(1, 2)]


def test_a_current_weekend_shift_counts_by_its_station() -> None:
    home = [resident() for _ in range(2)]
    friday = date(2026, 12, 4)
    rule = StaffingRule(UNIT, False, frozenset(r.id for r in home), {friday: 2}, {}, {friday: frozenset({STATION})})
    for station_id, expected in ((STATION, []), (OTHER_STATION, [(1, 2)])):
        result = solve(SolverInput(
            days=[friday], residents=home, slots=[], on_call_days={home[0].id: {friday}},
            weekend_days=frozenset({friday}), staffing=[rule], shift_length_hours=21,
            fixed_station_ids={(home[0].id, friday): station_id},
        ))
        assert [(entry.available, entry.required) for entry in result.shortages] == expected


def test_a_friday_on_call_goes_to_residents_the_daily_schedule_can_spare() -> None:
    """The ICU needs both its residents on Friday, and its on-call isn't linked to it: others take the shift."""
    icu, others = [resident() for _ in range(2)], [resident() for _ in range(2)]
    friday = date(2026, 12, 4)
    rule = StaffingRule(OTHER_UNIT, False, frozenset(r.id for r in icu), {friday: 2})
    result = run([*icu, *others], [slot(friday)], days=[friday], staffing=[rule], shift_length_hours=21)
    assert result.shortages == []
    assert result.shifts[0].resident_id in {r.id for r in others}


def test_a_short_shift_also_takes_the_resident_out_of_that_days_schedule() -> None:
    home = [resident() for _ in range(2)]
    rule = StaffingRule(UNIT, False, frozenset(r.id for r in home), {DEC[0]: 2})
    long_shift = run(home, [slot(DEC[0])], days=DEC[:1], staffing=[rule], shift_length_hours=26)
    short_shift = run(home, [slot(DEC[0])], days=DEC[:1], staffing=[rule], shift_length_hours=24)
    assert long_shift.shortages == []
    assert [(entry.date, entry.available, entry.required) for entry in short_shift.shortages] == [(DEC[0], 1, 2)]


# --- Helpers ---

def test_weekend_days_include_holidays_and_eves() -> None:
    tuesday, wednesday, friday, saturday = date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 4), date(2026, 12, 5)
    special = {tuesday: SpecialDateType.PARTIAL_DAY, wednesday: SpecialDateType.SABBATICAL}
    assert weekend_days([tuesday, wednesday, date(2026, 12, 3), friday, saturday], special) == {tuesday, wednesday, friday, saturday}


@dataclass
class FakeVersion:
    effective_from: date = date(2026, 1, 1)
    version: int = 1
    is_retired: bool = False
    recurrence_type: Optional[RecurrenceType] = RecurrenceType.WEEKLY
    recurrence_base_date: Optional[date] = None
    recurrence_interval: Optional[int] = None
    active_days: Optional[list[int]] = None
    active_on_sabbatical: bool = False
    active_on_half_day: bool = False
    optional: bool = False
    is_secondary: bool = False
    pull_from_units: bool = False
    min_staff_members: Optional[int] = 2
    min_staff_on_half_day: Optional[int] = 1
    min_staff_on_sabbatical: Optional[int] = None
    assignee_type: StationAssigneeType = StationAssigneeType.RESIDENT


def test_required_daily_staff_sums_the_mandatory_stations_active_that_day() -> None:
    every_day = FakeVersion(active_days=[0, 1, 2, 3, 4, 5, 6])
    weekdays = FakeVersion(active_days=[0, 1, 2, 3, 4], min_staff_members=None)
    optional = FakeVersion(active_days=[0, 1, 2, 3, 4, 5, 6], optional=True)
    tuesday, friday, saturday = date(2026, 12, 1), date(2026, 12, 4), date(2026, 12, 5)
    required = required_daily_staff({1: [every_day], 2: [weekdays], 3: [optional]}, [tuesday, friday, saturday], {})
    assert required == {tuesday: 2 + 1, friday: 1, saturday: 2}
    assert daily_minimum(every_day, tuesday, {tuesday: SpecialDateType.PARTIAL_DAY}) == 1


def test_rotational_minimum_skips_weekends_holidays_and_their_eves() -> None:
    tuesday, friday, saturday = date(2026, 12, 1), date(2026, 12, 4), date(2026, 12, 5)
    assert is_rotational_minimum_day(tuesday, {})
    assert not is_rotational_minimum_day(friday, {})
    assert not is_rotational_minimum_day(saturday, {})
    assert not is_rotational_minimum_day(tuesday, {tuesday: SpecialDateType.SABBATICAL})
    assert not is_rotational_minimum_day(tuesday, {tuesday: SpecialDateType.PARTIAL_DAY})


def test_a_resident_is_in_the_department_without_a_rotation_or_on_one_named_for_it() -> None:
    names = {1: "מחלקה", 2: "ICU", 3: "Ward"}
    assert is_in_department([], names)
    assert is_in_department([1], names) and is_in_department([3], names)
    assert not is_in_department([2], names)
    # A rotation since deleted reads as the department, as on the FE.
    assert is_in_department([99], names)


def test_staff_activity_by_month() -> None:
    member = GenerationStaffMember(uuid4(), UNIT, {}, "2026-11", "2027-01")
    assert is_active_in_month(member, "2026-12")
    assert not is_active_in_month(member, "2026-10")
    assert not is_active_in_month(member, "2027-01")


def test_generation_refuses_slots_of_units_not_generated() -> None:
    @dataclass(frozen=True)
    class Unit:
        id: UUID
        is_nurtured: bool = False
        min_rotational_residents: Optional[int] = None

    request = OnCallGenerationRequest.model_validate({
        "unitIds": [str(UNIT)],
        "slots": [{"date": "2026-12-01", "stationId": STATION, "unitId": str(OTHER_UNIT), "required": 1}],
    })
    with pytest.raises(OnCallGenerationError) as error:
        OnCallGenerationService._validate([Unit(UNIT), Unit(OTHER_UNIT)], DEC, request)
    assert error.value.code == "on_call_slot_unit_not_generated"


def test_generation_takes_optional_slots_only_offered_to_a_generated_priority_unit() -> None:
    @dataclass(frozen=True)
    class Unit:
        id: UUID
        is_nurtured: bool = False
        min_rotational_residents: Optional[int] = None

    def validate(priority_unit_id: UUID) -> None:
        request = OnCallGenerationRequest.model_validate({
            "unitIds": [str(UNIT)],
            "slots": [{
                "date": "2026-12-01", "stationId": STATION, "unitId": str(OTHER_UNIT), "required": 1,
                "priorityUnitId": str(priority_unit_id), "isOptional": True,
            }],
        })
        OnCallGenerationService._validate([Unit(UNIT), Unit(OTHER_UNIT)], DEC, request)

    validate(UNIT)
    with pytest.raises(OnCallGenerationError) as error:
        validate(OTHER_UNIT)
    assert error.value.code == "on_call_optional_slot_invalid"


def test_every_unit_needs_its_stations_minimum_and_a_nurtured_one_also_its_rotational_one() -> None:
    """A regular unit counts its department residents; a nurtured one (ICU, NICU, ER) those rotating in and its own."""
    home_unit, icu = uuid4(), uuid4()
    department, rotating, away, icu_own = uuid4(), uuid4(), uuid4(), uuid4()
    icu_rotation, other_rotation = 7, 8

    class Repository:
        def nurtured_unit_by_rotation(self, division_id: UUID) -> dict[int, UUID]:
            return {icu_rotation: icu}

        def rotation_names(self, division_id: UUID) -> dict[int, str]:
            return {icu_rotation: "ICU", other_rotation: "קהילה"}

        def blocked_days(self, unit_ids: list[UUID], month: str) -> dict:
            return {}

        def staff_members(self, unit_ids: list[UUID]) -> list[GenerationStaffMember]:
            return [
                GenerationStaffMember(department, home_unit, {}, None, None),
                GenerationStaffMember(rotating, home_unit, {"2026-12": [icu_rotation]}, None, None),
                GenerationStaffMember(away, home_unit, {"2026-12": [other_rotation]}, None, None),
                GenerationStaffMember(icu_own, icu, {}, None, None),
            ]

    class Stations:
        def get_unit_versions(self, unit_id: UUID) -> dict:
            return {1: [FakeVersion(active_days=[0, 1, 2, 3, 4, 5, 6], min_staff_members=1)]}

        def get_on_call_station_ids(self, station_ids: list[int]) -> dict[int, list[int]]:
            return {1: [11]}

    service = OnCallGenerationService(Repository(), None, None, Stations(), None)  # type: ignore[arg-type]
    units = [GenerationUnit(home_unit, False, None), GenerationUnit(icu, True, 1)]
    rules = service._staffing_rules(uuid4(), "2026-12", units, DEC[:7], {})
    by_kind = {(rule.unit_id, rule.is_nurtured): rule for rule in rules}
    assert set(by_kind) == {(home_unit, False), (icu, False), (icu, True)}
    assert by_kind[(home_unit, False)].resident_ids == {department}
    assert by_kind[(icu, False)].resident_ids == {rotating, icu_own}
    assert by_kind[(icu, True)].resident_ids == {rotating}
    # The rotational minimum skips the weekend; the stations' doesn't.
    assert date(2026, 12, 5) in by_kind[(icu, False)].required_by_date
    assert date(2026, 12, 5) not in by_kind[(icu, True)].required_by_date
    # On weekend days, the on-call stations linked to the working stations.
    assert by_kind[(icu, False)].linked_station_ids_by_date == {day: frozenset({11}) for day in DEC[3:5]}


def test_the_rosters_daily_staffing_leaves_out_the_rotational_minimum() -> None:
    unit_id, member = uuid4(), uuid4()
    station_rule = StaffingRule(unit_id, False, frozenset({member}), {DEC[3]: 3}, {}, {DEC[3]: frozenset({11})})
    rotational_rule = StaffingRule(unit_id, True, frozenset({member}), {DEC[0]: 1})

    class Repository:
        def residents_units(self, division_id: UUID) -> list[GenerationUnit]:
            return [GenerationUnit(unit_id, True, 1)]

    class Settings:
        def get_general_settings(self, division_id: UUID) -> SimpleNamespace:
            return SimpleNamespace(shift_length_hours=26)

    class SpecialDates:
        def get_types_for_unit(self, unit_id: UUID, start: date, end: date) -> dict:
            return {}

    service = OnCallGenerationService(Repository(), Settings(), None, None, SpecialDates())  # type: ignore[arg-type]
    service._staffing_rules = lambda *args: [station_rule, rotational_rule]  # type: ignore[method-assign]
    [unit] = service.get_daily_staffing(uuid4(), "2026-12").units
    assert (unit.unit_id, unit.required_by_date) == (unit_id, {DEC[3]: 3})
    assert unit.linked_on_call_station_ids_by_date == {DEC[3]: [11]}


def test_solver_workers_and_time_limit_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ON_CALL_SOLVER_WORKERS", raising=False)
    monkeypatch.delenv("ON_CALL_SOLVER_TIME_LIMIT_SECONDS", raising=False)
    assert (solver_workers(), solver_time_limit_seconds()) == (2, 40.0)
    monkeypatch.setenv("ON_CALL_SOLVER_WORKERS", "4")
    monkeypatch.setenv("ON_CALL_SOLVER_TIME_LIMIT_SECONDS", "30")
    assert (solver_workers(), solver_time_limit_seconds()) == (4, 30.0)


@pytest.mark.parametrize("value", ["", "0", "-1", "two"])
def test_an_invalid_solver_workers_setting_falls_back_to_the_default(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("ON_CALL_SOLVER_WORKERS", value)
    assert solver_workers() == 2


def test_phases_out_of_time_are_reported_as_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    run_phase = OnCallModel.run

    def out_of_time_on_totals(self, phase, objective, seconds, held):
        solver, status = run_phase(self, phase, objective, seconds, held)
        return solver, cp_model.UNKNOWN if phase == Phase.TOTALS else status

    team, slots = [resident() for _ in range(3)], [slot(day) for day in DEC[:6]]
    assert run(team, slots).skipped_phases == []
    monkeypatch.setattr(OnCallModel, "run", out_of_time_on_totals)
    assert run(team, slots).skipped_phases == [Phase.TOTALS]


# --- Preferred stations ---

BOTH_STATIONS = frozenset({STATION, OTHER_STATION})


def test_residents_take_only_the_stations_preferred_for_them() -> None:
    prefers = replace(resident(stations=BOTH_STATIONS), preferred_station_ids=frozenset({OTHER_STATION}))
    anyone = resident(stations=BOTH_STATIONS)
    days = DEC[:12:3]
    result = run([prefers, anyone], [slot(day, station) for day in days for station in BOTH_STATIONS], days=DEC[:12])
    assert result.unfilled_slots == []
    assert station_counts(result, [prefers, anyone], STATION) == [0, 4]
    assert station_counts(result, [prefers, anyone], OTHER_STATION) == [4, 0]


def test_a_preferred_station_is_kept_even_at_the_cost_of_a_want_or_an_unfilled_slot() -> None:
    prefers = replace(
        resident(stations=BOTH_STATIONS, preferences={DEC[0]: 2}), preferred_station_ids=frozenset({OTHER_STATION}),
    )
    # Dec 1, wanted, has only the station that isn't preferred.
    result = run([prefers], [slot(DEC[0])], days=DEC[:3])
    assert result.shifts == []
    assert [entry.slot.date for entry in result.unfilled_slots] == [DEC[0]]
    assert [entry.date for entry in result.wants_without_slot] == [DEC[0]]


def test_a_resident_preferred_for_no_station_their_unit_populates_is_idle() -> None:
    prefers = replace(resident(stations=BOTH_STATIONS), preferred_station_ids=frozenset({OTHER_STATION}))
    result = run([prefers, resident()], [slot(DEC[0])], days=DEC[:2])
    assert [(entry.resident_id, entry.reason.value) for entry in result.idle_residents] == [
        (prefers.id, "no_eligible_station"),
    ]


def test_preferred_stations_dont_draw_the_extra_shifts_to_whoever_has_them() -> None:
    """Preferred stations are a rule, not a reward: rewarding each shift in them drew shifts to whoever had one, all
    of them when the solver ran out of time for the even totals."""
    prefers = [replace(resident(stations=BOTH_STATIONS), preferred_station_ids=frozenset({OTHER_STATION})) for _ in range(2)]
    others = [resident(stations=BOTH_STATIONS) for _ in range(4)]
    days = DEC[:21:3]
    result = run(prefers + others, [slot(day, station) for day in days for station in BOTH_STATIONS], days=DEC[:21])
    assert result.unfilled_slots == []
    totals = [len(days_of(result, member.id)) for member in prefers + others]
    assert max(totals) - min(totals) <= 1


def test_without_preferred_shift_counts_their_phase_is_left_out(monkeypatch: pytest.MonkeyPatch) -> None:
    phases: list[Phase] = []
    original = OnCallModel.run

    def spy(self, phase, *args):
        phases.append(phase)
        return original(self, phase, *args)

    monkeypatch.setattr(OnCallModel, "run", spy)
    run([resident(), resident()], [slot(DEC[0])], days=DEC[:3])
    assert Phase.SHIFT_COUNTS not in phases


# --- Preferred number of shifts ---

def test_a_resident_gets_the_number_of_shifts_preferred_for_them() -> None:
    fewer = replace(resident(), preferred_shift_count=3)
    others = [resident() for _ in range(2)]
    days = DEC[:24:2]  # 12 shifts: 4 each on average, but the one preferred for 3
    result = run([fewer, *others], [slot(day) for day in days], days=DEC[:24])
    assert len(days_of(result, fewer.id)) == 3
    assert sorted(len(days_of(result, other.id)) for other in others) == [4, 5]
    assert result.shift_count_misses == []


def test_a_preferred_number_of_shifts_far_below_the_average_is_ignored() -> None:
    fewer = replace(resident(), preferred_shift_count=2)  # below ⅔ of the average 4
    others = [resident() for _ in range(2)]
    days = DEC[:24:2]
    result = run([fewer, *others], [slot(day) for day in days], days=DEC[:24])
    assert sorted(len(days_of(result, member.id)) for member in [fewer, *others]) == [4, 4, 4]
    # Ignored, so not a miss either.
    assert result.shift_count_misses == []


def test_a_preferred_number_of_shifts_counts_the_current_ones_and_a_miss_is_reported() -> None:
    more = replace(resident(), preferred_shift_count=5)
    # Already on call Dec 1; only two more slots there to take.
    result = run(
        [more, resident()], [slot(DEC[4]), slot(DEC[8])], days=DEC[:10], on_call_days={more.id: {DEC[0]}},
    )
    assert days_of(result, more.id) == [DEC[4], DEC[8]]
    assert [(miss.resident_id, miss.preferred, miss.given) for miss in result.shift_count_misses] == [(more.id, 5, 3)]


def test_a_want_comes_before_the_preferred_number_of_shifts() -> None:
    # 3 shifts for 2: 1.5 on average, so 1 is weighed — but both wanted days come first.
    one = replace(resident(preferences={DEC[0]: 2, DEC[4]: 2}), preferred_shift_count=1)
    result = run([one, resident()], [slot(DEC[0]), slot(DEC[2]), slot(DEC[4])], days=DEC[:6])
    assert days_of(result, one.id) == [DEC[0], DEC[4]]
    assert [(miss.preferred, miss.given) for miss in result.shift_count_misses] == [(1, 2)]


# --- External physicians ---

def external(preferences: Optional[dict[date, int]] = None, shift_count: Optional[int] = None) -> SolverResident:
    return replace(resident(preferences=preferences, is_external=True), preferred_shift_count=shift_count)


def test_an_external_physician_without_a_number_of_shifts_takes_only_the_days_they_want() -> None:
    physician = external(preferences={DEC[2]: 2})
    # No one else: the other days stay unfilled rather than go to them.
    result = run([physician], [slot(day) for day in DEC[:6]], days=DEC[:6])
    assert days_of(result, physician.id) == [DEC[2]]
    assert len(result.unfilled_slots) == 5


def test_an_external_physician_gets_their_days_and_others_up_to_their_number_of_shifts() -> None:
    physician = external(preferences={DEC[0]: 2, DEC[1]: -2, DEC[3]: -2}, shift_count=3)
    residents = [resident() for _ in range(3)]
    result = run([physician, *residents], [slot(day) for day in DEC[:10]], days=DEC[:10])
    taken = days_of(result, physician.id)
    assert DEC[0] in taken and len(taken) == 3
    assert DEC[1] not in taken and DEC[3] not in taken
    assert result.shift_count_misses == []
    assert result.unfilled_slots == []


def test_an_external_physician_is_not_given_past_their_number_of_shifts() -> None:
    physician = external(shift_count=2)
    # Alone: the slots they'd fill past their number stay unfilled.
    result = run([physician], [slot(day) for day in DEC[:10]], days=DEC[:10])
    assert len(days_of(result, physician.id)) == 2
    assert len(result.unfilled_slots) == 8


def test_an_external_physician_gets_every_wanted_day_even_past_their_number_of_shifts() -> None:
    physician = external(preferences={DEC[0]: 2, DEC[4]: 2, DEC[8]: 2}, shift_count=1)
    result = run([physician, resident()], [slot(day) for day in DEC[:10]], days=DEC[:10])
    assert days_of(result, physician.id) == [DEC[0], DEC[4], DEC[8]]


def test_an_external_physicians_number_of_shifts_counts_their_current_ones() -> None:
    physician = external(shift_count=3)
    result = run(
        [physician, resident(), resident()], [slot(day) for day in DEC[3:10]], days=DEC[:10],
        on_call_days={physician.id: {DEC[0]}},
    )
    assert len(days_of(result, physician.id)) == 2


def test_an_external_physicians_number_of_shifts_is_not_held_to_the_units_average() -> None:
    # Far below the residents' average — a resident's would be ignored, theirs is kept.
    physician = external(shift_count=1)
    residents = [resident() for _ in range(2)]
    result = run([physician, *residents], [slot(day) for day in DEC[:24:2]], days=DEC[:24])
    assert len(days_of(result, physician.id)) == 1
    assert result.shift_count_misses == []


def test_an_external_physician_is_never_given_two_days_in_a_row() -> None:
    # Wanting two days in a row, and a number that would fill every day: still never back to back, even next to a
    # current shift.
    physician = external(preferences={DEC[2]: 2, DEC[3]: 2}, shift_count=10)
    result = run([physician], [slot(day) for day in DEC[:10]], days=DEC[:10], on_call_days={physician.id: {DEC[6]}})
    taken = sorted([*days_of(result, physician.id), DEC[6]])
    assert all((later - earlier).days > 1 for earlier, later in zip(taken, taken[1:]))
    assert DEC[5] not in taken and DEC[7] not in taken


def optional(day: date) -> SolverSlot:
    """Another unit's (not generated) day of a station UNIT has priority in."""
    return replace(slot(day, unit_id=OTHER_UNIT, priority_unit_id=UNIT), is_optional=True)


def test_an_external_physician_makes_up_their_number_with_their_priority_stations_other_days() -> None:
    physician = external(preferences={DEC[0]: 2, DEC[4]: -2}, shift_count=3)
    # Their own unit's slot only on the day they want; the rest, other units' days they may take.
    result = run([physician], [slot(DEC[0]), *[optional(day) for day in DEC[2:8]]], days=DEC[:8])
    taken = days_of(result, physician.id)
    assert DEC[0] in taken and DEC[4] not in taken and len(taken) == 3
    # The optional days left empty aren't missing.
    assert result.unfilled_slots == []
    assert result.shift_count_misses == []


def test_optional_slots_go_only_to_whom_they_are_offered() -> None:
    without_number, own = external(), resident()
    other_units = resident(unit_id=OTHER_UNIT)
    result = run([without_number, own, other_units], [optional(day) for day in DEC[:4]], days=DEC[:4])
    # Neither the other unit's resident, nor the priority unit's who didn't ask (no number of shifts either).
    assert result.shifts == []
    assert result.unfilled_slots == []


def test_an_external_physicians_days_making_up_their_number_avoid_sandwiches() -> None:
    physician = external(shift_count=3)
    # Days 1 to 9: 3 shifts fit with two days off between each.
    result = run([physician], [optional(day) for day in DEC[:9]], days=DEC[:9])
    taken = days_of(result, physician.id)
    assert len(taken) == 3
    assert all((later - earlier).days > 2 for earlier, later in zip(taken, taken[1:]))


def test_an_external_physician_gets_a_sandwich_when_their_number_needs_it() -> None:
    physician = external(shift_count=3)
    # Days 1 to 5: only 1, 3 and 5 give 3 shifts.
    result = run([physician], [optional(day) for day in DEC[:5]], days=DEC[:5])
    assert days_of(result, physician.id) == [DEC[0], DEC[2], DEC[4]]
    assert result.shift_count_misses == []
    assert result.sandwich_days == []


def test_an_external_physician_with_turn_units_generated_too_is_spread_and_the_rest_shared_evenly() -> None:
    """A "turns" station of two other units, UNIT its priority unit: the physician's days are picked first and spread
    out, then the two units share the rest evenly."""
    turn_a, turn_b = uuid4(), uuid4()
    physician = external(shift_count=4)
    residents = [resident(unit_id=unit_id) for unit_id in (turn_a, turn_a, turn_b, turn_b)]
    days = DEC[:20]
    slots = [
        slot(day, unit_id=(turn_a, turn_b)[index % 2], priority_unit_id=UNIT, turn_unit_ids=frozenset({turn_a, turn_b}))
        for index, day in enumerate(days)
    ]
    # Many weekend days in a row (Dec 4–11): what the two units' sharing prefers (here, evening out their weekend
    # days) mustn't pick the physician's days and bunch them there.
    result = solve(SolverInput(
        days=days, residents=[physician, *residents], slots=slots, on_call_days={}, weekend_days=frozenset(DEC[3:11]),
        staffing=[], shift_length_hours=24, turns_station_ids=frozenset({STATION}), time_limit_seconds=10,
    ))
    taken = days_of(result, physician.id)
    assert len(taken) == 4
    assert all((later - earlier).days > 2 for earlier, later in zip(taken, taken[1:]))
    by_unit = [sum(1 for shift in result.shifts if shift.unit_id == unit_id) for unit_id in (turn_a, turn_b)]
    assert by_unit == [8, 8]
    assert result.unfilled_slots == []


def test_an_external_physician_may_get_a_sandwich() -> None:
    # Wanting Dec 1 and Dec 3, with no one else for either: both, around a day off.
    physician = external(preferences={DEC[0]: 2, DEC[2]: 2})
    result = run([physician, resident()], [slot(DEC[0]), slot(DEC[2])], days=DEC[:4])
    assert days_of(result, physician.id) == [DEC[0], DEC[2]]
    assert result.sandwich_days == []


# --- Wanted days next to each other ---

def test_wanted_days_in_a_row_are_honored_by_one_of_them_without_a_sandwich() -> None:
    """Dec 2-4 wanted: Dec 3 honors all three; Dec 2 and 4 would honor no more, and make a sandwich."""
    wants = resident(preferences={DEC[1]: 2, DEC[2]: 2, DEC[3]: 2})
    result = run([wants, resident(), resident()], [slot(day) for day in DEC[1:4]], days=DEC[:5])
    assert result.unfilled_slots == []
    assert days_of(result, wants.id) == [DEC[2]]
    assert result.sandwich_days == [] and result.unhonored_wants == []


def test_a_wanted_day_next_to_one_taken_is_not_reported_unhonored() -> None:
    wants = resident(preferences={DEC[1]: 2, DEC[2]: 1})
    result = run([wants], [slot(DEC[1]), slot(DEC[2])], days=DEC[:4])
    assert days_of(result, wants.id) == [DEC[1]]
    assert result.unhonored_wants == []


def test_wanted_days_far_enough_apart_in_a_long_run_are_all_given() -> None:
    """Dec 2-5 wanted: Dec 2 and 5 honor all four without a sandwich."""
    wants = resident(preferences={day: 2 for day in DEC[1:5]})
    result = run([wants, resident(), resident()], [slot(day) for day in DEC[1:5]], days=DEC[:6])
    assert days_of(result, wants.id) == [DEC[1], DEC[4]]
    assert result.sandwich_days == []


def test_a_wanted_run_still_wins_a_contested_day_only_by_its_own_wants() -> None:
    """Both want Dec 3; the first also wants Dec 2, which they take, leaving Dec 3 to the other."""
    run_wanter, single = resident(preferences={DEC[1]: 2, DEC[2]: 2}), resident(preferences={DEC[2]: 2})
    result = run([run_wanter, single], [slot(DEC[1]), slot(DEC[2])], days=DEC[:4])
    assert days_of(result, run_wanter.id) == [DEC[1]]
    assert days_of(result, single.id) == [DEC[2]]
    assert result.unhonored_wants == []


def test_a_units_extra_weekend_shift_goes_to_whom_has_fewer_shifts() -> None:
    """7 shifts for 2 residents, 3 on weekend days: whoever has 3 shifts gets 2 of the weekend ones, not who has 4."""
    days = DEC[:21]
    # Three days apart: any of them can be either's, without sandwiches.
    open_days = days[::3]
    team = [resident(), resident()]
    result = solve(SolverInput(
        days=days, residents=team, slots=[slot(day) for day in open_days], on_call_days={},
        weekend_days=frozenset(open_days[:3]), staffing=[], shift_length_hours=24, time_limit_seconds=10,
    ))
    assert result.unfilled_slots == []
    totals = {member.id: len(days_of(result, member.id)) for member in team}
    weekends = {member.id: sum(day in open_days[:3] for day in days_of(result, member.id)) for member in team}
    assert sorted(totals.values()) == [3, 4]
    assert weekends[min(totals, key=lambda resident_id: totals[resident_id])] == 2
