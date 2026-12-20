import logging
from typing import Optional
from uuid import UUID

from app.context import get_current_user_label
from app.models.models import OnCallSchedulingVersion, OnCallVersionKind
from app.repositories.on_call_scheduling_version_repository import OnCallSchedulingVersionRepository
from app.repositories.on_call_shift_repository import OnCallShiftRepository, OnCallVersionConflictError
from app.schemas.schemas import (
    OnCallSchedulingHistoryResponse,
    OnCallSchedulingEntityWrite,
    OnCallSchedulingSave,
    OnCallSchedulingSaveResponse,
    OnCallSchedulingVersionEntityResponse,
)
from app.services.on_call_constraint_service import OnCallConstraintService
from app.services.on_call_day_station_service import OnCallDayStationService
from app.services.on_call_settings_service import OnCallSettingsService
from app.services.on_call_shift_service import OnCallShiftService

logger = logging.getLogger(__name__)


class OnCallUnitScopeError(Exception):
    """A save with another unit's roster or constraints, in a division that handles on-call per unit (400)."""

    def __init__(self, message: str):
        self.code = "on_call_unit_scope"
        self.message = message
        super().__init__(message)


# How a conflict message names each kind of entity, and the verb that agrees with it.
_KIND_LABELS = {
    OnCallVersionKind.CONSTRAINTS: ("on-call constraints", "were"),
    OnCallVersionKind.ROSTER: ("on-call roster", "was"),
    OnCallVersionKind.DAY_STATIONS: ("day stations", "were"),
}


class OnCallSchedulingService:
    """The on-call scheduling page's saves: a unit's on-call constraints and the division's rosters and day stations,
    written together under one shared version — the number its history, view and restore go by. When the division
    handles on-call per unit (its `scheduling_scope` setting), each of these covers only the requested unit
    — except that day stations may be any unit's, as a station is transferred from one unit to another."""

    def __init__(
        self,
        version_repository: OnCallSchedulingVersionRepository,
        shift_repository: OnCallShiftRepository,
        constraint_service: OnCallConstraintService,
        shift_service: OnCallShiftService,
        day_station_service: OnCallDayStationService,
        settings_service: OnCallSettingsService,
    ):
        self.version_repository = version_repository
        self.shift_repository = shift_repository
        self.constraint_service = constraint_service
        self.shift_service = shift_service
        self.day_station_service = day_station_service
        self.settings_service = settings_service

    def save(
        self, unit_id: UUID, division_id: UUID, month: str, data: OnCallSchedulingSave, created_by: Optional[UUID],
        may_save_any_units_roster: bool = False,
    ) -> OnCallSchedulingSaveResponse:
        """Validates everything, then writes it all under one new version, atomically. When the division handles
        on-call per unit, the constraints must be `unit_id`'s, and so must the rosters unless
        `may_save_any_units_roster` (a division admin or owner), or they're a nurtured unit's: the residents who staff
        it come from the division's units, whose admins may all edit it."""
        scoped_unit_ids: set[UUID] = set() if may_save_any_units_roster else {
            roster.unit_id for roster in data.rosters if not self.version_repository.is_nurtured(roster.unit_id)
        }
        if data.constraints:
            scoped_unit_ids.add(data.constraints.unit_id)
        unit_ids = scoped_unit_ids | {roster.unit_id for roster in data.rosters}
        unit_ids |= {changes.unit_id for changes in data.day_stations}
        if not unit_ids:
            raise ValueError("Nothing to save")
        if any(self.version_repository.division_of(saved_unit_id) != division_id for saved_unit_id in unit_ids):
            raise ValueError("Unit not found in this division")
        if scoped_unit_ids - {unit_id} and self.settings_service.is_unit_scoped(division_id):
            raise OnCallUnitScopeError(
                "On-call is handled per unit in this division, so only the unit's own "
                + ("constraints" if may_save_any_units_roster else "roster and constraints") + " can be saved",
            )

        if data.constraints:
            self.constraint_service.validate_entries(
                data.constraints.unit_id, month, data.account_id, data.constraints.entries,
            )
        for roster in data.rosters:
            self.shift_service.validate_shifts(roster.unit_id, division_id, month, roster.entries)
        for changes in data.day_stations:
            self.day_station_service.validate_entries(division_id, month, changes.entries)

        def write(version_row: OnCallSchedulingVersion) -> int:
            # Under the division+month's lock the new version holds, so no other save can change them meanwhile.
            self._check_base_versions(month, data, version_row.version - 1)
            for changes in data.day_stations:
                self.day_station_service.write_entries(
                    changes.unit_id, division_id, month, changes.entries, created_by, version_row,
                )
            if data.constraints:
                self.constraint_service.write_entries(
                    data.constraints.unit_id, month, data.constraints.entries, created_by, version_row,
                )
            for roster in data.rosters:
                self.shift_service.write_shifts(
                    roster.unit_id, division_id, month, roster.entries, data.is_published, created_by, version_row,
                )
            return version_row.version

        version = self.version_repository.transaction(division_id, month, created_by, write)
        logger.info(
            "Saved on-call scheduling version %d (division_id=%s, month=%s, units=%d, published=%s) by %s",
            version, division_id, month, len(unit_ids), data.is_published, get_current_user_label(),
        )
        return OnCallSchedulingSaveResponse(version=version)

    def _check_base_versions(self, month: str, data: OnCallSchedulingSave, latest: int) -> None:
        """Raises OnCallVersionConflictError when an entity was saved since the client loaded it: its latest
        version (as of the division+month's `latest`) isn't the write's `base_version`."""
        writes: list[tuple[OnCallVersionKind, OnCallSchedulingEntityWrite]] = [
            *((OnCallVersionKind.DAY_STATIONS, changes) for changes in data.day_stations),
            *([(OnCallVersionKind.CONSTRAINTS, data.constraints)] if data.constraints else []),
            *((OnCallVersionKind.ROSTER, roster) for roster in data.rosters),
        ]
        for kind, entity in writes:
            if entity.base_version is None:
                continue
            current = self.version_repository.resolve(entity.unit_id, month, kind, latest) or 0
            if current != entity.base_version:
                label, verb = _KIND_LABELS[kind]
                unit_name = self.version_repository.unit_name(entity.unit_id)
                logger.info(
                    "Refused stale on-call %s save (unit_id=%s, month=%s, base_version=%d, current=%d)",
                    kind.value, entity.unit_id, month, entity.base_version, current,
                )
                raise OnCallVersionConflictError(
                    "on_call_version_conflict",
                    f"The {label} of {unit_name or 'a unit'} {verb} changed by someone else since you opened "
                    f"{'it' if verb == 'was' else 'them'}. Reload the page to see the changes.",
                )

    def get_history(self, unit_id: UUID, division_id: UUID, month: str) -> list[OnCallSchedulingHistoryResponse]:
        """The division+month's versions, newest first — per unit, only what each saved for `unit_id`."""
        unit_scoped = self.settings_service.is_unit_scoped(division_id)
        history = []
        for version_row in self.version_repository.get_history(division_id, month):
            entities = [entity for entity in version_row.entities if not unit_scoped or entity.unit_id == unit_id]
            if unit_scoped and not entities:
                continue
            roster_unit_ids = [entity.unit_id for entity in entities if entity.kind == OnCallVersionKind.ROSTER]
            history.append(OnCallSchedulingHistoryResponse(
                version=version_row.version,
                created_at=version_row.created_at,
                created_by=version_row.created_by,
                entities=[
                    OnCallSchedulingVersionEntityResponse(unit_id=entity.unit_id, kind=entity.kind.value)
                    for entity in entities
                ],
                published_unit_ids=(
                    self.shift_repository.get_published_unit_ids(roster_unit_ids, month, version_row.version)
                    if roster_unit_ids else []
                ),
            ))
        return history

    def unpublish(self, unit_id: UUID, division_id: UUID, month: str, version: int) -> None:
        """Unpublishes every roster the version published — per unit, only `unit_id`'s."""
        version_row = self.version_repository.get_version(division_id, month, version)
        if not version_row:
            raise ValueError(f"On-call scheduling version {version} not found for {month}")
        entities = version_row.entities
        if self.settings_service.is_unit_scoped(division_id):
            entities = [entity for entity in entities if entity.unit_id == unit_id]
            if not entities:
                raise ValueError(f"On-call scheduling version {version} has nothing for this unit in {month}")
        roster_unit_ids = [entity.unit_id for entity in entities if entity.kind == OnCallVersionKind.ROSTER]
        self.shift_repository.unpublish_versions(roster_unit_ids, month, version)
        logger.info(
            "Unpublished on-call scheduling version %d (division_id=%s, month=%s, unit_ids=%s) by %s",
            version, division_id, month, [str(roster_unit_id) for roster_unit_id in roster_unit_ids], get_current_user_label(),
        )
