import logging
from collections import defaultdict
from datetime import date, timedelta
from typing import Optional
from uuid import UUID

from app.context import get_current_user_label
from app.models.models import ScheduleVersion, StationVersion
from app.repositories.on_call_shift_repository import month_bounds
from app.repositories.schedule_repository import ScheduleRepository
from app.repositories.station_repository import version_in_effect
from app.schemas.schemas import PulledAssignmentsResponse, PulledStationDay
from app.services.station_service import StationService

logger = logging.getLogger(__name__)


def _sends_to(versions: list[StationVersion], unit_id: UUID, day: date) -> bool:
    """Whether the station these versions are of sends its residents to the unit on `day`."""
    version = version_in_effect(versions, day)
    return version is not None and not version.is_retired and version.related_unit_id == unit_id


class SchedulePullService:
    """Nurtured units' stations populated from other units' schedules: who each connected station sends each day, by its
    unit's latest published schedule (drafts are for that unit's admins only)."""

    def __init__(self, repository: ScheduleRepository, station_service: StationService):
        self.repository = repository
        self.station_service = station_service

    def get_pulled_assignments(self, unit_id: UUID, month: str) -> PulledAssignmentsResponse:
        pulling = {
            station_id: versions for station_id, versions in self.station_service.get_unit_versions(unit_id).items()
            if any(version.pull_from_units for version in versions)
        }
        connected_ids = sorted({
            connected_id for versions in pulling.values() for version in versions if version.pull_from_units
            for connected_id in version.pulled_station_ids
        })
        unit_by_station = self.station_service.get_unit_ids(connected_ids)
        connected_versions = self.station_service.get_versions(connected_ids)
        published = {
            source_unit_id: self.repository.get_latest_published(source_unit_id, month)
            for source_unit_id in set(unit_by_station.values())
        }
        sent = self._sent_by_station_day(list(published.values()), set(connected_ids))

        days: list[PulledStationDay] = []
        unpublished: set[UUID] = set()
        start, end = month_bounds(month)
        for day in (start + timedelta(days=offset) for offset in range((end - start).days)):
            for station_id, versions in pulling.items():
                version = version_in_effect(versions, day)
                if version is None or version.is_retired or not version.pull_from_units:
                    continue
                connected = [
                    i for i in version.pulled_station_ids
                    if i in unit_by_station and _sends_to(connected_versions.get(i, []), unit_id, day)
                ]
                unpublished.update(unit_by_station[i] for i in connected if published[unit_by_station[i]] is None)
                known = [i for i in connected if published[unit_by_station[i]] is not None]
                if known:
                    staff_member_ids = list(dict.fromkeys(member for i in known for member in sent[day, i]))
                    days.append(PulledStationDay(date=day, station_id=station_id, staff_member_ids=staff_member_ids))

        logger.info(
            "Pulled %d station days from other units, %d of them without a published schedule (unit_id=%s, month=%s) by %s",
            len(days), len(unpublished), unit_id, month, get_current_user_label(),
        )
        return PulledAssignmentsResponse(days=days, unpublished_unit_ids=sorted(unpublished))

    def _sent_by_station_day(
        self, versions: list[Optional[ScheduleVersion]], station_ids: set[int],
    ) -> dict[tuple[date, int], list[UUID]]:
        """The staff members in each connected station each day, without those only on standby."""
        sent: dict[tuple[date, int], list[UUID]] = defaultdict(list)
        for version in versions:
            if version is None:
                continue
            for row in self.repository.get_stations(version.id):
                if row.station_id in station_ids:
                    sent[row.date, row.station_id].extend(
                        a.staff_member_id for a in row.assignments if a.staff_member_id and not a.is_stand_by
                    )
        return sent
