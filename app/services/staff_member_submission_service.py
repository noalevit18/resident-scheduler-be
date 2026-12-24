import logging
from datetime import date, timedelta
from typing import Optional
from uuid import UUID

from app.models.models import ConstraintTypeScope, FridayMode, SpecialDateType, StaffMember, SubmissionScope
from app.repositories.constraint_repository import month_bounds
from app.repositories.staff_member_submission_repository import StaffMemberSubmissionRepository
from app.services.constraint_type_service import ConstraintTypeService
from app.services.on_call_station_service import OnCallStationService
from app.services.special_date_service import SpecialDateService
from app.services.staff_member_submission_metadata_service import StaffMemberSubmissionMetadataService
from app.services.staff_service import StaffService
from app.services.unit_service import UnitService
from app.services.authorization_service import AuthorizationError
from app.schemas.schemas import (
    MemberMonthlySubmissionUpdate, OnCallShiftsPullResponse, StaffMemberSubmissionEntry, SubmissionFeature,
    SubmittedOnCallShiftResponse,
)
from app.context import get_current_user_label

logger = logging.getLogger(__name__)

FRIDAY = 4  # date.weekday()


class StaffMemberSubmissionService:
    """The daily schedule's self-serve submission form: a date's constraint
    type or Friday rank and the on-call shift the member submits for it, plus
    the month's general comment. On-call constraints have their own form
    (OnCallSubmissionService). Open to the unit's staff of
    any type and, in a nurtured unit, to the residents rotating into it that month: they submit only there, not in
    their home unit."""

    def __init__(
        self,
        repository: StaffMemberSubmissionRepository,
        submission_metadata_service: StaffMemberSubmissionMetadataService,
        staff_service: StaffService,
        special_date_service: SpecialDateService,
        constraint_type_service: ConstraintTypeService,
        on_call_station_service: OnCallStationService,
        unit_service: UnitService,
    ):
        self.repository = repository
        self.submission_metadata_service = submission_metadata_service
        self.staff_service = staff_service
        self.special_date_service = special_date_service
        self.constraint_type_service = constraint_type_service
        self.on_call_station_service = on_call_station_service
        self.unit_service = unit_service

    def _resolve_self(self, unit_id: UUID, month: str, current_user: dict) -> StaffMember:
        """The caller's staff record in the unit, else their resident record rotating into it in `month`."""
        member = (
            self.staff_service.find_logged_in_member(unit_id, month, current_user)
            or self.staff_service.find_logged_in_rotational_resident(unit_id, month, current_user)
        )
        if member is None:
            raise ValueError("Logged-in user has no staff member record in this unit")
        return member

    def is_rotational_resident(self, unit_id: UUID, month: str, current_user: dict) -> bool:
        """Whether the caller rotates into nurtured unit `unit_id` in `month` from another unit."""
        return self.staff_service.find_logged_in_rotational_resident(unit_id, month, current_user) is not None

    def get_member_month(
        self, unit_id: UUID, month: str, current_user: dict, staff_member_id: Optional[UUID] = None,
        is_admin: bool = False,
    ):
        """Defaults to the logged-in caller's own submission. `staff_member_id`
        fetches a specific member's instead — allowed for an admin, or for a
        regular member passing their own id (equivalent to omitting it);
        any other id is denied, per the "only their own submission" scope
        AuthorizationService documents as this service's responsibility to
        enforce."""
        if staff_member_id is None:
            staff_member = self._resolve_self(unit_id, month, current_user)
            target_id = staff_member.id
        elif is_admin:
            if staff_member_id not in self.staff_service.get_unit_member_ids([staff_member_id], unit_id, month):
                raise ValueError("Staff member not found")
            target_id = staff_member_id
        else:
            staff_member = self._resolve_self(unit_id, month, current_user)
            if staff_member.id != staff_member_id:
                raise AuthorizationError("You can only view your own submission")
            target_id = staff_member_id
        return self.repository.get_by_member_month(unit_id, target_id, month)

    def has_submitted_this_month(self, unit_id: UUID, current_user: dict) -> Optional[bool]:
        month = date.today().strftime("%Y-%m")
        staff_member = self.staff_service.find_logged_in_member(unit_id, month, current_user)
        if staff_member is None:
            return None
        return self.repository.has_member_submitted(unit_id, staff_member.id, month)

    def get_submission_status(self, unit_id: UUID, month: str):
        """One row per staff member who submits in the unit this month, flagging
        whether they have submitted anything (any entry, including the general
        comment) yet: its own staff and the residents rotating into it. Its own
        residents rotating into a nurtured unit submit there, so they're listed
        only if they submitted here."""
        submitted_ids = self.repository.get_submitted_staff_ids(unit_id, month)
        rotated_out_ids = self.staff_service.get_rotated_out_ids(unit_id, month)
        members = [
            m for m in self.staff_service.get_all_members(unit_id)
            if m.id not in rotated_out_ids or m.id in submitted_ids
        ] + self.staff_service.get_rotational_residents(unit_id, month)
        return [
            {"staff_member_id": m.id, "name": m.name, "submitted": m.id in submitted_ids}
            for m in members
        ]

    def _ranked_fridays(self, unit_id: UUID, month: str) -> list[date]:
        """The Fridays of `month` a member can rank: every calendar Friday except
        those the unit's account marked as a sabbatical. Their count is the
        month's highest allowed rank."""
        start, end = month_bounds(month)
        special_types = self.special_date_service.get_types_for_unit(unit_id, start, end)
        day = start + timedelta(days=(FRIDAY - start.weekday()) % 7)
        fridays = []
        while day < end:
            if special_types.get(day) != SpecialDateType.SABBATICAL:
                fridays.append(day)
            day += timedelta(days=7)
        return fridays

    def _validate_friday_ranks(self, unit_id: UUID, month: str, dated_entries: list[StaffMemberSubmissionEntry]):
        """In ranking mode a member ranks the month's Fridays (unique ranks,
        1..number of Fridays) in place of "want" types; otherwise no ranks."""
        ranked_entries = [e for e in dated_entries if e.rank is not None]
        if self.submission_metadata_service.get_friday_mode(unit_id, month) != FridayMode.RANKING:
            if ranked_entries:
                raise ValueError("Fridays can only be ranked when the month is in ranking mode")
            return

        fridays = set(self._ranked_fridays(unit_id, month))
        ranks = [e.rank for e in ranked_entries if e.rank is not None]
        for entry in ranked_entries:
            if entry.date not in fridays:
                raise ValueError(f"{entry.date} is not a Friday that can be ranked")
        if any(rank > len(fridays) for rank in ranks):
            raise ValueError(f"Ranks must be between 1 and {len(fridays)}")
        if len(set(ranks)) != len(ranks):
            raise ValueError("Each rank can be used only once per month")

        friday_type_ids = [e.constraint_type_id for e in dated_entries if e.date in fridays and e.constraint_type_id is not None]
        preferences = self.constraint_type_service.get_preferences_by_ids(friday_type_ids)
        if any(preference > 0 for preference in preferences.values()):
            raise ValueError("Rank Fridays instead of marking them as wanted")

    def _validate_constraint_types(self, unit_id: UUID, dated_entries: list[StaffMemberSubmissionEntry]):
        """A schedule constraint must use a schedule type from the unit's account."""
        type_ids = {e.constraint_type_id for e in dated_entries if e.constraint_type_id is not None}
        existing = self.constraint_type_service.get_existing_ids_for_unit(
            list(type_ids), unit_id, ConstraintTypeScope.SCHEDULE,
        )
        if type_ids - existing:
            raise ValueError("Constraint type not found")

    def _validate_on_call_stations(self, unit_id: UUID, dated_entries: list[StaffMemberSubmissionEntry]):
        """A submitted on-call shift must be at an active on-call station of the unit's division."""
        station_ids = {e.on_call_station_id for e in dated_entries if e.on_call_station_id is not None}
        if not station_ids:
            return
        unit = self.unit_service.get_unit_details(unit_id)
        if not unit:
            raise ValueError("Unit not found")
        existing = self.on_call_station_service.get_by_ids(list(station_ids), unit["division_id"], include_deleted=False)
        if station_ids - set(existing.keys()):
            raise ValueError("On-call station not found")

    def pull_on_call_shifts(self, unit_id: UUID, month: str, pulled_by: Optional[UUID]) -> OnCallShiftsPullResponse:
        """The on-call shifts submitted in the unit for the month, or by its own members in any unit, and those the
        previous pull brought in that are no longer submitted — each with the member's own unit, whose roster holds their shifts. Records what was
        pulled with the pull. The roster itself isn't changed: the on-call scheduling page applies both to its draft."""
        rows = self.repository.get_on_call_shifts(unit_id, month)
        current = {(row.staff_member_id, row.date, row.on_call_station_id) for row in rows}
        previous = {
            (UUID(staff_id), date.fromisoformat(day), station_id)
            for staff_id, day, station_id in self.submission_metadata_service.get_pull_details(
                unit_id, month, SubmissionFeature.on_call,
            ).get("shifts", [])
        }
        removed = previous - current
        members = self.staff_service.get_members_by_ids({staff_id for staff_id, _, _ in current | removed})
        unit_by_member = {member.id: member.unit_id for member in members}

        def to_responses(shifts: set[tuple[UUID, date, int]]) -> list[SubmittedOnCallShiftResponse]:
            return [
                SubmittedOnCallShiftResponse(
                    unit_id=unit_by_member[staff_id], staff_member_id=staff_id, date=day, on_call_station_id=station_id,
                )
                for staff_id, day, station_id in sorted(shifts, key=lambda shift: (shift[1], str(shift[0])))
                if staff_id in unit_by_member
            ]

        self.submission_metadata_service.mark_pulled(
            unit_id, month, SubmissionFeature.on_call, pulled_by,
            {"shifts": [[str(staff_id), day.isoformat(), station_id] for staff_id, day, station_id in sorted(
                current, key=lambda shift: (shift[1], str(shift[0])),
            )]},
        )
        response = OnCallShiftsPullResponse(shifts=to_responses(current), removed=to_responses(removed))
        logger.info(
            "Pulled %d submitted on-call shifts, %d no longer submitted (unit_id=%s, month=%s) by %s",
            len(response.shifts), len(response.removed), unit_id, month, get_current_user_label(),
        )
        return response

    def update_member_month(
        self, unit_id: UUID, month: str, data: MemberMonthlySubmissionUpdate, current_user: dict, empty: bool = False,
    ):
        staff_member = self._resolve_self(unit_id, month, current_user)
        if staff_member.unit_id == unit_id and self.staff_service.is_rotated_out(staff_member, month):
            logger.info("Refused a home-unit submission of rotating resident %s (unit_id=%s, month=%s)",
                        staff_member.id, unit_id, month)
            raise AuthorizationError("This month's requests are submitted in the unit you rotate into")

        general_comment_entries = [e for e in data.entries if e.date is None]
        if len(general_comment_entries) > 1:
            raise ValueError("Only one general-comment entry (date=null) is allowed per request")

        dated_entries = [e for e in data.entries if e.date is not None]
        seen_dates = {e.date for e in dated_entries}
        if len(seen_dates) != len(dated_entries):
            raise ValueError("Only one submission entry is allowed per date")

        if any(
            e.constraint_type_id is not None or e.rank is not None or e.on_call_station_id is not None
            for e in dated_entries
        ):
            self.submission_metadata_service.assert_window_open(unit_id, month, SubmissionScope.SCHEDULE)

        self._validate_constraint_types(unit_id, dated_entries)
        self._validate_on_call_stations(unit_id, dated_entries)
        self._validate_friday_ranks(unit_id, month, dated_entries)

        # A member's on-call shifts for a month are the ones of their latest submission: those submitted before in
        # another unit (e.g. their home unit, before a rotation was set) are taken off with this save.
        cleared = self.repository.clear_on_call_shifts_in_other_units(unit_id, staff_member.id, month)
        if cleared:
            logger.info("Cleared %d on-call shifts staff_member_id=%s submitted for %s outside unit_id=%s",
                        cleared, staff_member.id, month, unit_id)
        rows = self.repository.upsert_many(unit_id, staff_member.id, month, data.entries, submitted_empty=empty)
        logger.info(
            "Updated %d submission entries (unit_id=%s, staff_member_id=%s, month=%s, empty=%s) by %s",
            len(rows), unit_id, staff_member.id, month, empty, get_current_user_label(),
        )
        return rows
