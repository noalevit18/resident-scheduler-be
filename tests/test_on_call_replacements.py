import time
from dataclasses import replace
from datetime import date, timedelta
from typing import Optional
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.context import bind_current_user
from app.dependencies import (
    get_authorization_service,
    get_on_call_generation_service,
    get_on_call_settings_service,
    get_unit_service,
)
from app.repositories.on_call_generation_repository import GenerationUnit
from app.routers import on_call_router
from app.schemas.schemas import OnCallGenerationRequest, OnCallReplacementRequest
from app.services.authorization_service import AuthorizationError
from app.services.on_call_generation_service import OnCallGenerationError, OnCallGenerationService
from app.services.on_call_replacement_solver import ReplacementInput, ReplacementOption, find_replacements
from app.services.on_call_solver import ProposedShift, SolverInput, SolverResident, SolverSlot, weekend_days

UNIT = uuid4()
OTHER_UNIT = uuid4()
REPLACED = str(uuid4())
ER, ER_RELEASER = 1, 2
BOTH = frozenset({ER, ER_RELEASER})
# December 2026 starts on a Tuesday.
DEC = [date(2026, 12, 1) + timedelta(days=offset) for offset in range(31)]


def resident(stations: frozenset[int] = BOTH, preferences: Optional[dict[date, int]] = None, unit_id: UUID = UNIT) -> SolverResident:
    return SolverResident(uuid4(), unit_id, False, True, stations, preferences or {})


def shift(member: SolverResident, day: date, station_id: int = ER) -> ProposedShift:
    return ProposedShift(member.id, member.unit_id, day, station_id)


def suggest(
    residents: list[SolverResident], current: list[ProposedShift], day: date, station_id: int = ER_RELEASER,
    leaving: Optional[SolverResident] = None, fixed: Optional[list[ProposedShift]] = None,
    previous: Optional[dict[UUID, set[date]]] = None, **limits: int,
) -> list[ReplacementOption]:
    return find_replacements(ReplacementInput(
        base=SolverInput(
            days=DEC, residents=residents, slots=[], on_call_days=previous or {}, weekend_days=weekend_days(DEC, {}),
            staffing=[], shift_length_hours=26,
        ),
        slot=SolverSlot(day, station_id, UNIT, None, 1),
        current_shifts=current + (fixed or []),
        movable_shifts=frozenset(current),
        leaving_resident_id=leaving.id if leaving else None,
        **limits,
    ))


def test_someone_free_takes_the_slot_without_touching_other_shifts() -> None:
    free, busy = resident(), resident()
    # Moving the busy one over for the free one to take their place would be pointless.
    options = suggest([free, busy], [shift(busy, DEC[9])], DEC[9])
    assert [(option.assigned, option.unassigned) for option in options] == [([shift(free, DEC[9], ER_RELEASER)], [])]


def test_two_residents_trading_stations_that_day_come_first() -> None:
    leaving, same_day, free = resident(), resident(), resident()
    trade, direct = suggest([leaving, same_day, free], [shift(same_day, DEC[9])], DEC[9], leaving=leaving)
    assert trade.assigned == [shift(same_day, DEC[9], ER_RELEASER), shift(leaving, DEC[9])]
    assert all((load.shifts_before, load.shifts_after) == (1, 1) for load in trade.loads)
    assert direct.assigned == [shift(free, DEC[9], ER_RELEASER)]


def test_a_same_day_move_then_a_free_resident_then_another_days_shift() -> None:
    uncertified = resident(stations=frozenset({ER}))
    same_day, free, next_day = resident(), resident(), resident()
    options = suggest(
        [uncertified, same_day, free, next_day], [shift(same_day, DEC[9]), shift(next_day, DEC[10])], DEC[9],
    )
    assert [option.assigned[0].resident_id for option in options] == [same_day.id, free.id, next_day.id]
    assert options[0].assigned[1] == shift(uncertified, DEC[9])


def test_the_one_leaving_a_cant_day_gets_no_station_that_day() -> None:
    leaving, same_day, free = resident(preferences={DEC[9]: -2}), resident(), resident()
    options = suggest([leaving, same_day, free], [shift(same_day, DEC[9])], DEC[9], leaving=leaving)
    assert [option.assigned for option in options] == [[shift(free, DEC[9], ER_RELEASER)]]


def test_same_day_options_leave_room_for_others() -> None:
    leaving, *same_day = [resident(stations=frozenset(range(1, 9))) for _ in range(6)]
    free = [resident() for _ in range(3)]
    current = [shift(member, DEC[9], station) for station, member in enumerate(same_day, start=3)]
    options = suggest([leaving, *same_day, *free], current, DEC[9], leaving=leaving)
    takers = [option.assigned[0].resident_id for option in options]
    assert len(takers) == 5
    assert set(takers[:3]) <= {member.id for member in same_day}
    assert set(takers[3:]) <= {member.id for member in free}


def test_the_replaced_resident_is_switched_with_the_taker_before_just_losing_the_shift() -> None:
    """Taken off with a station that no longer runs that day, and uncertified for the one that replaced it."""
    replaced, free, later = resident(stations=frozenset({ER})), resident(), resident()
    swap, plain = suggest([replaced, free, later], [shift(later, DEC[19])], DEC[9], leaving=replaced)
    assert swap.assigned == [shift(later, DEC[9], ER_RELEASER), shift(replaced, DEC[19])]
    assert all(load.shifts_before == load.shifts_after for load in swap.loads)
    assert plain.assigned == [shift(free, DEC[9], ER_RELEASER)]


def test_a_swap_is_with_the_taker_not_with_someone_busier() -> None:
    replaced, taker, busy = resident(stations=frozenset({ER})), resident(), resident(stations=frozenset({ER}))
    current = [shift(taker, DEC[19]), *(shift(busy, DEC[day]) for day in (13, 16, 22, 25, 28))]
    options = suggest([replaced, taker, busy], current, DEC[9], leaving=replaced)
    assert [option.unassigned for option in options] == [[shift(taker, DEC[19])]]


def test_a_plain_replacement_is_offered_even_with_many_swaps() -> None:
    replaced, free, *others = [resident() for _ in range(9)]
    current = [shift(member, DEC[day]) for day, member in enumerate(others, start=15)]
    options = suggest([replaced, free, *others], current, DEC[9], leaving=replaced)
    assert [len(option.assigned) for option in options] == [2, 2, 2, 2, 1]


def test_staying_on_call_on_a_prefer_not_day_is_no_new_cost() -> None:
    leaving, same_day = resident(), resident(preferences={DEC[9]: -1})
    [trade] = suggest([leaving, same_day], [shift(same_day, DEC[9])], DEC[9], leaving=leaving)
    assert trade.prefer_not_shifts == []


def test_each_option_has_a_different_resident_the_least_loaded_first() -> None:
    loaded, light, busiest = resident(), resident(), resident(stations=frozenset({ER}))
    current = [shift(loaded, DEC[0]), shift(busiest, DEC[6]), shift(busiest, DEC[20])]
    options = suggest([loaded, light, busiest], current, DEC[9])
    assert [option.assigned[0].resident_id for option in options] == [light.id, loaded.id]


def test_a_weekend_is_not_handed_to_someone_with_as_many_already() -> None:
    """Dec 12, 19 and 26 are Saturdays. The one leaving has more shifts, but as many weekends."""
    leaving, as_many, fewer = resident(), resident(), resident()
    fixed = [
        shift(leaving, DEC[25]), shift(leaving, DEC[2]), shift(as_many, DEC[18]), shift(as_many, DEC[25]),
        shift(fewer, DEC[18]),
    ]
    options = suggest([leaving, as_many, fewer], [], DEC[11], leaving=leaving, fixed=fixed)
    assert [option.assigned[0].resident_id for option in options] == [fewer.id]


def test_a_shift_is_not_handed_to_someone_with_as_many_already() -> None:
    leaving, as_many, fewer = resident(), resident(), resident()
    options = suggest([leaving, as_many, fewer], [], DEC[9], leaving=leaving, fixed=[shift(as_many, DEC[20])])
    assert [option.assigned[0].resident_id for option in options] == [fewer.id]


def test_a_swap_may_hand_a_weekend_to_someone_with_fewer() -> None:
    leaving, taker = resident(stations=frozenset({ER})), resident()
    # A Thursday's shift for a Saturday's: the weekend moves to the one leaving, who has none.
    [swap] = suggest([leaving, taker], [shift(taker, DEC[18])], DEC[9], leaving=leaving)
    assert swap.assigned == [shift(taker, DEC[9], ER_RELEASER), shift(leaving, DEC[18])]


def test_a_swap_that_changes_no_ones_weekends_comes_before_one_that_evens_them() -> None:
    """A Thursday's shift: for a Friday's, which the taker has had more of (last month too), or for a Tuesday's."""
    leaving, weekend, weekday = resident(stations=frozenset({ER})), resident(), resident()
    weekend = replace(weekend, previous_weekend_shifts=3)
    current = [shift(weekend, DEC[17]), shift(weekday, DEC[7])]
    fixed = [shift(leaving, DEC[25]), shift(weekend, DEC[25]), shift(weekday, DEC[25])]
    options = suggest([leaving, weekend, weekday], current, DEC[2], leaving=leaving, fixed=fixed)
    assert [option.assigned[0].resident_id for option in options[:2]] == [weekday.id, weekend.id]
    assert all(load.weekend_shifts_before == load.weekend_shifts_after for load in options[0].loads)


def test_one_more_shift_for_someone_comes_before_a_swap_with_a_sandwich() -> None:
    leaving, swapper, free = resident(stations=frozenset({ER})), resident(), resident()
    # The swapper is on call on the 8th: the 10th makes the 9th a sandwich's middle.
    fixed = [shift(swapper, DEC[7]), shift(leaving, DEC[26]), shift(free, DEC[27])]
    options = suggest([leaving, swapper, free], [shift(swapper, DEC[16])], DEC[9], leaving=leaving, fixed=fixed)
    assert [option.assigned[0].resident_id for option in options] == [free.id, swapper.id]
    assert [len(option.sandwich_days) for option in options] == [0, 1]


def test_no_sandwiches_when_there_are_enough_other_options() -> None:
    sandwiched, *free = [resident() for _ in range(4)]
    fixed = [shift(sandwiched, DEC[7]), *(shift(member, DEC[26]) for member in free)]
    options = suggest([sandwiched, *free], [], DEC[9], fixed=fixed)
    assert {option.assigned[0].resident_id for option in options} == {member.id for member in free}


def test_a_sandwich_that_is_already_there_is_no_new_one() -> None:
    leaving, same_day = resident(), resident()
    fixed = [shift(same_day, DEC[7])]
    options = suggest([leaving, same_day, resident(), resident(), resident()], [shift(same_day, DEC[9])], DEC[9], leaving=leaving, fixed=fixed)
    assert options[0].assigned[0].resident_id == same_day.id


def test_an_empty_weekend_does_not_go_to_the_busiest() -> None:
    busiest, other, weekdays = resident(), resident(), resident(stations=frozenset({ER}))
    fixed = [
        shift(busiest, DEC[18]), shift(busiest, DEC[25]), shift(other, DEC[18]),
        *(shift(weekdays, DEC[day]) for day in (1, 6, 13, 20)),
    ]
    options = suggest([busiest, other, weekdays], [], DEC[11], fixed=fixed)
    assert [option.assigned[0].resident_id for option in options] == [other.id]


def test_unfair_options_are_offered_when_there_is_no_other() -> None:
    leaving, *busy = [resident() for _ in range(5)]
    fixed = [shift(member, day) for member in busy for day in (DEC[18], DEC[25])]
    options = suggest([leaving, *busy], [], DEC[11], leaving=leaving, fixed=fixed)
    assert len(options) == 2


def test_the_only_certified_resident_gives_up_the_next_days_shift_to_someone_else() -> None:
    certified, other = resident(), resident(stations=frozenset({ER}))
    current = [shift(certified, DEC[10])]
    [option] = suggest([certified, other], current, DEC[9])
    assert option.assigned == [shift(certified, DEC[9], ER_RELEASER), shift(other, DEC[10])]
    assert option.unassigned == current


def test_a_resident_leaving_a_shift_can_swap_it_with_the_one_who_takes_it() -> None:
    leaving, taker = resident(), resident()
    # The taker is on call the day after: only a swap frees them, and only the one leaving can take it.
    [option] = suggest([leaving, taker], [shift(taker, DEC[10])], DEC[9], leaving=leaving)
    assert option.assigned == [shift(taker, DEC[9], ER_RELEASER), shift(leaving, DEC[10])]
    by_resident = {load.resident_id: load for load in option.loads}
    assert (by_resident[leaving.id].shifts_before, by_resident[leaving.id].shifts_after) == (1, 1)


def test_no_trade_with_someone_uncertified_for_the_slot() -> None:
    leaving, uncertified = resident(), resident(stations=frozenset({ER}))
    assert suggest([leaving, uncertified], [shift(uncertified, DEC[9])], DEC[9], leaving=leaving) == []


def test_no_options_when_the_rules_leave_no_one() -> None:
    assert suggest([resident(preferences={DEC[9]: -2}), resident(stations=frozenset({ER}))], [], DEC[9]) == []


def test_fixed_shifts_never_move() -> None:
    certified, other = resident(), resident(stations=frozenset({ER}))
    assert suggest([certified, other], [], DEC[9], fixed=[shift(certified, DEC[10])]) == []


def test_the_previous_months_last_day_still_blocks_the_first() -> None:
    member = resident()
    assert suggest([member], [], DEC[0], previous={member.id: {DEC[0] - timedelta(days=1)}}) == []


def test_shifts_already_breaking_the_rules_stay_put_rather_than_leave_no_options() -> None:
    twice, free, busiest = resident(), resident(), resident(stations=frozenset({ER}))
    current = [shift(twice, DEC[2]), shift(twice, DEC[3])]
    fixed = [shift(busiest, DEC[day]) for day in (14, 20, 27)]
    options = suggest([twice, free, busiest], current, DEC[9], fixed=fixed)
    assert len(options) == 2
    assert all(option.unassigned == [] for option in options)


def test_a_current_shift_on_a_cant_day_may_stay() -> None:
    against, free, busiest = resident(preferences={DEC[2]: -2}), resident(), resident(stations=frozenset({ER}))
    fixed = [shift(busiest, DEC[14]), shift(busiest, DEC[20])]
    options = suggest([against, free, busiest], [shift(against, DEC[2])], DEC[9], fixed=fixed)
    assert {option.assigned[0].resident_id for option in options} == {against.id, free.id}
    assert all(option.unassigned == [] for option in options)


def test_a_station_with_two_residents_keeps_both_filled() -> None:
    certified, partner, other = resident(), resident(stations=frozenset({ER})), resident(stations=frozenset({ER}))
    current = [shift(certified, DEC[10]), shift(partner, DEC[10])]
    [option] = suggest([certified, partner, other], current, DEC[9])
    assert option.assigned == [shift(certified, DEC[9], ER_RELEASER), shift(other, DEC[10])]
    assert option.unassigned == [current[0]]


def test_reports_what_an_option_costs() -> None:
    # Dec 11 is a Friday; on call on the 9th too, the 10th becomes a sandwich's middle.
    member = resident(preferences={DEC[10]: -1})
    [option] = suggest([member], [shift(member, DEC[8])], DEC[10], fixed=[])
    assert [entry.date for entry in option.prefer_not_shifts] == [DEC[10]]
    assert [entry.date for entry in option.sandwich_days] == [DEC[9]]
    [load] = option.loads
    assert (load.shifts_before, load.shifts_after, load.weekend_shifts_before, load.weekend_shifts_after) == (1, 2, 0, 1)


def test_reports_a_wanted_shift_given_up() -> None:
    certified, other = resident(preferences={DEC[10]: 2}), resident(stations=frozenset({ER}))
    [option] = suggest([certified, other], [shift(certified, DEC[10])], DEC[9])
    assert [(entry.resident_id, entry.date) for entry in option.lost_wants] == [(certified.id, DEC[10])]


def test_no_more_options_than_asked_and_only_direct_ones_when_limited() -> None:
    assert len(suggest([resident() for _ in range(8)], [], DEC[9], max_options=3)) == 3
    certified, other = resident(), resident(stations=frozenset({ER}))
    assert suggest([certified, other], [shift(certified, DEC[10])], DEC[9], max_assignments=1) == []


def test_a_full_months_options_come_fast() -> None:
    team = [resident() for _ in range(30)]
    current = [shift(team[(4 * index + station) % 30], day, station) for index, day in enumerate(DEC) for station in (ER, 3)]
    team = [SolverResident(r.id, r.unit_id, False, True, frozenset({ER, ER_RELEASER, 3}), {}) for r in team]
    started = time.monotonic()
    options = suggest(team, current, DEC[14])
    assert len(options) == 5
    assert time.monotonic() - started < 12


# --- Service ---

RESIDENT, ADDITIONAL_STAFF = uuid4(), uuid4()


class Repository:
    def residents_units(self, division_id: UUID) -> list[GenerationUnit]:
        return [GenerationUnit(UNIT, False, None), GenerationUnit(OTHER_UNIT, False, None)]

    def turns_station_ids(self, division_id: UUID) -> set[int]:
        return set()

    def nurtured_unit_by_rotation(self, division_id: UUID) -> dict[int, UUID]:
        return {}

    def rotation_names(self, division_id: UUID) -> dict[int, str]:
        return {}

    def blocked_days(self, unit_ids: list[UUID], month: str) -> dict:
        return {}

    def staff_members(self, unit_ids: list[UUID]) -> list:
        return []

    def non_resident_ids(self, member_ids: list[UUID]) -> set[UUID]:
        return {ADDITIONAL_STAFF} & set(member_ids)


class Settings:
    shift_length_hours = 26

    def get_general_settings(self, division_id: UUID) -> "Settings":
        return self


class Empty:
    def get_by_month(self, unit_id: UUID, month: str) -> list:
        return []

    def get_unit_versions(self, unit_id: UUID) -> dict:
        return {}

    def get_on_call_station_ids(self, station_ids: list[int]) -> dict[int, list[int]]:
        return {}

    def get_types_for_unit(self, unit_id: UUID, start: date, end: date) -> dict:
        return {}


def request(**overrides: object) -> OnCallReplacementRequest:
    return OnCallReplacementRequest.model_validate({
        "date": "2026-12-10", "stationId": ER_RELEASER, "unitId": str(UNIT), **overrides,
    })


def service() -> OnCallGenerationService:
    return OnCallGenerationService(Repository(), Settings(), Empty(), Empty(), Empty())  # type: ignore[arg-type]


def test_the_service_takes_the_left_shift_off_in_every_option() -> None:
    leaving, taker = str(uuid4()), str(uuid4())
    left = {"residentId": leaving, "unitId": str(UNIT), "date": "2026-12-10", "stationId": ER_RELEASER, "isMovable": True}
    response = service().suggest_replacements(uuid4(), "2026-12", request(
        leavingResidentId=leaving,
        residents=[{"id": id_, "unitId": str(UNIT), "eligibleStationIds": [ER_RELEASER]} for id_ in (leaving, taker)],
        currentShifts=[left],
    ))
    [option] = response.options
    assert [str(entry.resident_id) for entry in option.assigned] == [taker]
    assert [str(entry.resident_id) for entry in option.unassigned] == [leaving]


def test_only_residents_are_given_shifts_whatever_staff_the_page_sends() -> None:
    sent = [{"id": str(id_), "unitId": str(UNIT), "eligibleStationIds": [ER]} for id_ in (RESIDENT, ADDITIONAL_STAFF)]
    generated = service().generate(uuid4(), "2026-12", OnCallGenerationRequest.model_validate({
        "unitIds": [str(UNIT)],
        "residents": sent,
        "slots": [{"date": "2026-12-10", "stationId": ER, "unitId": str(UNIT), "required": 2}],
    }))
    assert [shift.resident_id for shift in generated.shifts] == [RESIDENT]
    replacements = service().suggest_replacements(uuid4(), "2026-12", request(stationId=ER, residents=sent))
    assert {shift.resident_id for option in replacements.options for shift in option.assigned} == {RESIDENT}


@pytest.mark.parametrize("overrides, code", [
    ({"date": "2027-01-01"}, "on_call_slot_outside_month"),
    ({"leavingResidentId": REPLACED, "currentShifts": [
        {"residentId": REPLACED, "unitId": str(UNIT), "date": "2026-12-10", "stationId": ER},
    ]}, "on_call_replaced_resident_on_call"),
])
def test_the_service_refuses_a_slot_it_cannot_fill(overrides: dict, code: str) -> None:
    with pytest.raises(OnCallGenerationError) as error:
        service().suggest_replacements(uuid4(), "2026-12", request(**overrides))
    assert error.value.code == code


# --- Route ---

class Authz:
    """An admin of UNIT in the division."""
    def get_logged_in_user_or_raise(self, current_user: dict) -> object:
        return object()

    def require_admin_role(self, user: object) -> None:
        pass

    def authorize_division(self, user: object, division_id: UUID) -> None:
        pass

    def authorize_unit(self, user: object, unit_id: UUID) -> None:
        if unit_id != UNIT:
            raise AuthorizationError("This unit is not yours")


class Units:
    def get_unit_details(self, unit_id: UUID) -> dict:
        return {"division_id": uuid4()}


def post(unit_id: UUID, is_unit_scoped: bool) -> tuple[int, dict]:
    class ScopeSettings:
        def is_unit_scoped(self, division_id: UUID) -> bool:
            return is_unit_scoped

    app = FastAPI()
    app.include_router(on_call_router.router)
    app.dependency_overrides[bind_current_user] = lambda: {}
    app.dependency_overrides[get_authorization_service] = Authz
    app.dependency_overrides[get_unit_service] = Units
    app.dependency_overrides[get_on_call_settings_service] = ScopeSettings
    app.dependency_overrides[get_on_call_generation_service] = service
    response = TestClient(app).post("/onCall/replacements", params={"month": "2026-12"}, json={
        "date": "2026-12-10", "stationId": ER_RELEASER, "unitId": str(unit_id),
        "residents": [{"id": str(uuid4()), "unitId": str(unit_id), "eligibleStationIds": [ER_RELEASER]}],
        "currentShifts": [],
    })
    return response.status_code, response.json()


def test_the_route_answers_each_options_changes_and_cost() -> None:
    status_code, body = post(UNIT, is_unit_scoped=True)
    assert status_code == 200
    [option] = body["options"]
    assert option["assigned"][0]["station_id"] == ER_RELEASER
    assert option["loads"][0]["weekend_shifts_after"] == 0
    assert set(option) == {"assigned", "unassigned", "loads", "prefer_not_shifts", "lost_wants", "sandwich_days"}


def test_per_unit_only_the_units_admins_get_suggestions() -> None:
    with pytest.raises(AuthorizationError):
        post(OTHER_UNIT, is_unit_scoped=True)
    assert post(OTHER_UNIT, is_unit_scoped=False)[0] == 200
