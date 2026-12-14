from datetime import date
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.models.models import OnCallVersionKind
from app.repositories.on_call_shift_repository import OnCallVersionConflictError
from app.schemas.schemas import OnCallSchedulingSave
from app.services.on_call_day_station_service import OnCallDayStationError
from app.services.on_call_scheduling_service import OnCallSchedulingService
from tests.fake_on_call_versions import FakeVersionRepository

MONTH = "2099-01"
UNIT, OTHER_UNIT, ACCOUNT, USER = uuid4(), uuid4(), uuid4(), uuid4()
KINDS = {
    "constraints": OnCallVersionKind.CONSTRAINTS, "roster": OnCallVersionKind.ROSTER,
    "dayStations": OnCallVersionKind.DAY_STATIONS,
}


class RecordingEntityService:
    """Stands in for the constraint / shift / day-station services: validates via `reject`, records writes."""

    def __init__(self, versions: FakeVersionRepository, kind: str, writes: list, reject: Exception | None = None):
        self.versions, self.kind, self.writes, self.reject = versions, kind, writes, reject

    def _validate(self, *args: Any) -> None:
        if self.reject:
            raise self.reject

    validate_entries = validate_shifts = _validate

    def _write(self, unit_id: UUID, *args: Any) -> None:
        version_row = args[-1]
        self.writes.append((self.kind, unit_id, version_row.version))
        self.versions.record(version_row, unit_id, KINDS[self.kind])

    write_entries = write_shifts = _write


def _service(reject_day_stations: Exception | None = None, unit_scoped: bool = False) -> tuple[OnCallSchedulingService, FakeVersionRepository, list]:
    versions = FakeVersionRepository()
    writes: list[tuple[str, UUID, int]] = []
    service = OnCallSchedulingService(
        versions,  # type: ignore[arg-type]
        SimpleNamespace(get_published_unit_ids=lambda *args: []),  # type: ignore[arg-type]
        RecordingEntityService(versions, "constraints", writes),  # type: ignore[arg-type]
        RecordingEntityService(versions, "roster", writes),  # type: ignore[arg-type]
        RecordingEntityService(versions, "dayStations", writes, reject_day_stations),  # type: ignore[arg-type]
        SimpleNamespace(is_unit_scoped=lambda division_id: unit_scoped),  # type: ignore[arg-type]
    )
    return service, versions, writes


def _save(**fields: Any) -> OnCallSchedulingSave:
    return OnCallSchedulingSave.model_validate({"accountId": str(ACCOUNT), **fields})


def _roster(unit_id: UUID) -> dict:
    return {"unitId": str(unit_id), "entries": [{"date": "2099-01-03", "stationAssignments": {}}]}


def test_one_save_writes_every_entity_under_one_version() -> None:
    service, versions, writes = _service()
    first = service.save(
        UNIT, versions.division_id, MONTH,
        _save(
            constraints={"unitId": str(UNIT), "entries": []},
            rosters=[_roster(UNIT), _roster(OTHER_UNIT)],
            dayStations=[{"unitId": str(UNIT), "entries": []}],
        ),
        USER,
    )
    second = service.save(UNIT, versions.division_id, MONTH, _save(rosters=[_roster(UNIT)]), USER)

    assert (first.version, second.version) == (1, 2)
    assert writes == [
        ("dayStations", UNIT, 1), ("constraints", UNIT, 1), ("roster", UNIT, 1), ("roster", OTHER_UNIT, 1),
        ("roster", UNIT, 2),
    ]


def test_nothing_is_written_when_any_part_is_rejected() -> None:
    service, versions, writes = _service(reject_day_stations=OnCallDayStationError("bad", "bad"))
    with pytest.raises(OnCallDayStationError):
        service.save(
            UNIT, versions.division_id, MONTH,
            _save(rosters=[_roster(UNIT)], dayStations=[{"unitId": str(UNIT), "entries": []}]),
            USER,
        )
    assert (writes, versions.versions) == ([], [])


def test_rejects_an_empty_save_and_units_of_another_division() -> None:
    service, versions, _ = _service()
    with pytest.raises(ValueError):
        service.save(UNIT, versions.division_id, MONTH, _save(), USER)
    with pytest.raises(ValueError):
        service.save(UNIT, uuid4(), MONTH, _save(rosters=[_roster(UNIT)]), USER)


def test_day_station_entries_parse_with_their_unit() -> None:
    data = _save(dayStations=[{"unitId": str(UNIT), "entries": [{"date": "2099-01-05", "stationId": 1, "isAdded": True}]}])
    [changes] = data.day_stations
    assert (changes.unit_id, changes.entries[0].date) == (UNIT, date(2099, 1, 5))


# --- Simultaneous editors: each write's base_version ---

def _part(unit_id: UUID, base_version: int | None = None, roster: bool = False) -> dict:
    part = _roster(unit_id) if roster else {"unitId": str(unit_id), "entries": []}
    return part if base_version is None else {**part, "baseVersion": base_version}


def _saved(service: OnCallSchedulingService, versions: FakeVersionRepository, **fields: Any) -> int:
    return service.save(UNIT, versions.division_id, MONTH, _save(**fields), USER).version


def test_writes_from_the_current_versions_are_saved() -> None:
    service, versions, writes = _service()
    # 0: nothing saved yet.
    assert _saved(service, versions, rosters=[_part(UNIT, 0, roster=True)], dayStations=[_part(UNIT, 0)]) == 1
    assert _saved(service, versions, constraints=_part(UNIT, 0)) == 2
    # The roster and day stations are still at 1, though the division+month is now at 2.
    assert _saved(
        service, versions,
        constraints=_part(UNIT, 2), rosters=[_part(UNIT, 1, roster=True)], dayStations=[_part(UNIT, 1)],
    ) == 3
    assert len(writes) == 6


@pytest.mark.parametrize("stale, label", [
    ({"constraints": _part(UNIT, 0)}, "The on-call constraints of ICU were changed"),
    ({"rosters": [_part(OTHER_UNIT, 0, roster=True), _part(UNIT, 0, roster=True)]}, "The on-call roster of ICU was changed"),
    ({"dayStations": [_part(UNIT, 0)]}, "The day stations of ICU were changed"),
])
def test_a_write_from_a_stale_version_is_refused_and_nothing_is_written(stale: dict, label: str) -> None:
    service, versions, writes = _service()
    versions.unit_names[UNIT] = "ICU"
    _saved(service, versions, constraints=_part(UNIT), rosters=[_part(UNIT, roster=True)], dayStations=[_part(UNIT)])
    del writes[:]

    with pytest.raises(OnCallVersionConflictError) as error:
        _saved(service, versions, **stale)
    assert error.value.code == "on_call_version_conflict"
    assert error.value.message.startswith(label)
    assert error.value.message.endswith("Reload the page to see the changes.")
    assert (writes, [row.version for row in versions.versions]) == ([], [1])


def test_a_stale_write_of_a_unit_without_a_name_gets_a_generic_message() -> None:
    service, versions, _ = _service()
    _saved(service, versions, rosters=[_part(UNIT, roster=True)])
    with pytest.raises(OnCallVersionConflictError, match="The on-call roster of a unit was changed"):
        _saved(service, versions, rosters=[_part(UNIT, 0, roster=True)])


def test_a_write_without_a_base_version_overwrites() -> None:
    service, versions, _ = _service()
    _saved(service, versions, rosters=[_part(UNIT, roster=True)])
    assert _saved(service, versions, rosters=[_part(UNIT, roster=True)]) == 2


def test_editors_of_different_units_or_kinds_dont_conflict() -> None:
    service, versions, _ = _service()
    # Both loaded the page with nothing saved; one saves the unit's roster, then the other unit's and the unit's
    # constraints and day stations.
    assert _saved(service, versions, rosters=[_part(UNIT, 0, roster=True)]) == 1
    assert _saved(
        service, versions,
        constraints=_part(UNIT, 0), rosters=[_part(OTHER_UNIT, 0, roster=True)], dayStations=[_part(UNIT, 0)],
    ) == 2
    # Yet both are stale for the unit's roster now.
    with pytest.raises(OnCallVersionConflictError):
        _saved(service, versions, rosters=[_part(UNIT, 0, roster=True), _part(OTHER_UNIT, 2, roster=True)])


def test_base_version_parses_on_every_write() -> None:
    data = _save(constraints=_part(UNIT, 3), rosters=[_part(UNIT, 0, roster=True)], dayStations=[_part(UNIT)])
    assert data.constraints is not None
    assert (data.constraints.base_version, data.rosters[0].base_version, data.day_stations[0].base_version) == (3, 0, None)
    with pytest.raises(ValueError):
        _save(rosters=[_part(UNIT, -1, roster=True)])
