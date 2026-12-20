import logging
from collections import defaultdict
from typing import Any, Callable, Optional
from uuid import UUID

from app.models.models import ConstraintTypeScope
from app.repositories.constraint_repository import ConstraintRepository
from app.repositories.staff_member_submission_repository import StaffMemberSubmissionRepository
from app.services.staff_member_submission_metadata_service import StaffMemberSubmissionMetadataService
from app.services.constraint_type_service import ConstraintTypeService
from app.services.staff_service import StaffService
from app.schemas.schemas import (
    ConstraintEntry, MonthlyConstraintsUpdate, ConstraintUserComment, ConstraintUserComments, RotatedOutConstraintResponse,
    RotatedOutConstraintsResponse, SubmissionFeature,
)
from app.context import get_current_user_label

logger = logging.getLogger(__name__)


def get_users_comments(
    submissions, member_id_of: Callable[[Any], UUID] = lambda s: s.staff_member_id,
) -> list[ConstraintUserComments]:
    """Members' submission comments grouped per member — shared by the
    schedule and on-call constraints calendars. `member_id_of` gives the id
    the calendar lists the submitter under."""
    comments_by_member: dict = defaultdict(list)
    # On-call submissions only: the general row's preferred number of shifts.
    shift_count_by_member: dict = {}
    for s in submissions:
        if s.comment:
            comments_by_member[member_id_of(s)].append(ConstraintUserComment(date=s.date, comment=s.comment))
        shift_count = getattr(s, "preferred_shift_count", None)
        if s.date is None and shift_count is not None:
            shift_count_by_member[member_id_of(s)] = shift_count
    return [
        ConstraintUserComments(
            staff_member_id=staff_id, comments=comments_by_member.get(staff_id, []),
            preferred_shift_count=shift_count_by_member.get(staff_id),
        )
        for staff_id in [*comments_by_member, *(i for i in shift_count_by_member if i not in comments_by_member)]
    ]


class ConstraintService:
    def __init__(
        self,
        repository: ConstraintRepository,
        submission_repository: StaffMemberSubmissionRepository,
        submission_metadata_service: StaffMemberSubmissionMetadataService,
        constraint_type_service: ConstraintTypeService,
        staff_service: StaffService,
    ):
        self.repository = repository
        self.submission_repository = submission_repository
        self.submission_metadata_service = submission_metadata_service
        self.constraint_type_service = constraint_type_service
        self.staff_service = staff_service

    def get_users_comments(self, submissions) -> list[ConstraintUserComments]:
        return get_users_comments(submissions)

    def get_monthly_constraints(self, unit_id: UUID, month: str, version: int | None = None):
        if version is not None:
            rows = self.repository.get_by_version_id(unit_id, month, version)
        else:
            rows = self.repository.get_by_month(unit_id, month)
        submissions = self.submission_repository.get_by_unit_month(unit_id, month)
        return {"constraints": rows, "user_comments": self.get_users_comments(submissions)}

    def get_rotated_out_constraints(self, unit_id: UUID, month: str) -> RotatedOutConstraintsResponse:
        """What the unit's residents rotating into nurtured units have there in the month: the constraints those units'
        calendars hold, and the residents' comments. The residents' submissions count only once the nurtured unit has
        pulled them."""
        members_by_unit: dict[UUID, set[UUID]] = defaultdict(set)
        for member_id, rotation_unit_ids in self.staff_service.get_rotated_out_units(unit_id, month).items():
            for rotation_unit_id in rotation_unit_ids:
                members_by_unit[rotation_unit_id].add(member_id)

        constraints: list[RotatedOutConstraintResponse] = []
        pulled_submissions: list = []
        for rotation_unit_id, member_ids in members_by_unit.items():
            for row in self.repository.get_by_month(rotation_unit_id, month):
                held_ids = [member_id for member_id in row.staff_member_ids if member_id in member_ids]
                if not held_ids:
                    continue
                ranks = row.staff_member_ranks or {}
                constraints.append(RotatedOutConstraintResponse(
                    unit_id=rotation_unit_id, type_id=row.type_id, date=row.date, staff_member_ids=held_ids,
                    staff_member_ranks={i: ranks[str(i)] for i in held_ids if str(i) in ranks},
                ))
            pulled_at = self.submission_metadata_service.get_pulled_at(
                rotation_unit_id, month, SubmissionFeature.constraints,
            )
            if pulled_at is not None:
                pulled_submissions += [
                    s for s in self.submission_repository.get_by_unit_month(rotation_unit_id, month)
                    if s.staff_member_id in member_ids and s.updated_at <= pulled_at
                ]
        return RotatedOutConstraintsResponse(
            constraints=constraints, user_comments=self.get_users_comments(pulled_submissions),
        )

    def get_version_history(self, unit_id: UUID, month: str):
        return self.repository.get_version_history(unit_id, month)

    def update_monthly_constraints(
        self, unit_id: UUID, month: str, account_id: UUID, data: MonthlyConstraintsUpdate, created_by: Optional[UUID],
    ):
        type_ids: set = set()
        staff_ids: set = set()
        rank_dates: set = set()
        for entry in data.entries:
            if entry.date.strftime("%Y-%m") != month:
                raise ValueError(f"Entry date {entry.date} is not in month {month}")
            if entry.type_id is None:
                if entry.date in rank_dates:
                    raise ValueError(f"Only one Friday-rank entry is allowed per date ({entry.date})")
                rank_dates.add(entry.date)
            else:
                type_ids.add(entry.type_id)
            staff_ids.update(entry.staff_member_ids)

        existing_type_ids = self.constraint_type_service.get_existing_ids(
            list(type_ids), account_id, ConstraintTypeScope.SCHEDULE,
        )
        if type_ids - existing_type_ids:
            raise ValueError("Constraint type not found")

        # In a nurtured unit, the residents rotating into it that month take constraints there too.
        existing_staff_ids = self.staff_service.get_unit_member_ids(list(staff_ids), unit_id, month)
        if staff_ids - existing_staff_ids:
            raise ValueError("Staff member not found")

        rows = self.repository.save_entries_snapshot(unit_id, month, data.entries, created_by)
        logger.info(
            "Saved monthly constraints snapshot: %d entries (unit_id=%s, month=%s) by %s",
            len(rows), unit_id, month, get_current_user_label(),
        )
        return rows

    def pull_member_submissions(self, unit_id: UUID, month: str, created_by: Optional[UUID]):
        """Processes every staff member's `staff_member_submissions` rows
        (the ones carrying a constraint_type_id) for this unit+month into
        the official `constraints` calendar."""
        submissions = self.submission_repository.get_by_unit_month(unit_id, month)
        existing = self.repository.get_by_month(unit_id, month)
        user_comments = self.get_users_comments(submissions)

        # A ranked Friday is a submission with no constraint type; it lands
        # on the date's Friday-rank row, keyed (None, date).
        submitted: dict = defaultdict(list)
        ranks_by_key: dict = defaultdict(dict)
        for s in submissions:
            if s.date is None or (s.constraint_type_id is None and s.rank is None):
                continue
            submitted[(s.constraint_type_id, s.date)].append(s.staff_member_id)
            if s.constraint_type_id is None:
                ranks_by_key[(None, s.date)][s.staff_member_id] = s.rank

        merged: dict = {}
        submitted_ids_by_key: dict = {}
        for row in existing:
            key = (row.type_id, row.date)
            kept = [sid for sid in row.staff_member_ids if sid not in row.submitted_staff_member_ids]
            if kept:
                merged[key] = kept
                submitted_ids_by_key[key] = []  # whatever's left is manual, by construction
                for staff_id in kept:
                    if str(staff_id) in row.staff_member_ranks:
                        ranks_by_key[key].setdefault(staff_id, row.staff_member_ranks[str(staff_id)])
        for key, staff_ids in submitted.items():
            target = merged.setdefault(key, [])
            for staff_id in staff_ids:
                if staff_id not in target:
                    target.append(staff_id)
            submitted_ids_by_key[key] = list(staff_ids)  # this pair's provenance is exactly today's submitters

        entries = [
            ConstraintEntry(
                type_id=type_id, date=entry_date, staff_member_ids=staff_ids,
                staff_member_ranks=ranks_by_key.get((type_id, entry_date), {}) if type_id is None else {},
            )
            for (type_id, entry_date), staff_ids in merged.items()
        ]

        rows = self.repository.save_entries_snapshot(
            unit_id, month, entries, created_by, carry_forward_untouched=False,
            submitted_staff_member_ids_by_key=submitted_ids_by_key,
        )
        self.submission_metadata_service.mark_pulled(unit_id, month, SubmissionFeature.constraints, created_by)
        logger.info(
            "Pulled %d submission-derived entries into constraints (unit_id=%s, month=%s) by %s",
            len(rows), unit_id, month, get_current_user_label(),
        )
        return {"constraints": rows, "user_comments": user_comments}
