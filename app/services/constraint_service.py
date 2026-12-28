import logging
from collections import defaultdict
from datetime import date
from typing import Any, Callable, Optional
from uuid import UUID

from app.models.models import ConstraintTypeScope
from app.repositories.constraint_repository import ConstraintRepository
from app.repositories.staff_member_submission_repository import StaffMemberSubmissionRepository
from app.services.staff_member_submission_metadata_service import StaffMemberSubmissionMetadataService
from app.services.constraint_type_service import ConstraintTypeService
from app.services.staff_service import StaffService
from app.schemas.schemas import (
    ConstraintEntry, MonthlyConstraintsUpdate, ConstraintUserComment, ConstraintUserComments, SubmissionFeature,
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


ConstraintKey = tuple[Optional[int], date]


class ConstraintService:
    """A unit's monthly constraints calendar. A resident rotating into a nurtured unit has their constraints in both
    calendars, their own unit's and the nurtured unit's: every change to them in one (a save or a pull) is copied to the
    other as a new version, so both calendars, and their histories, hold the same constraints for them. Their own unit's
    calendar is the one that counts: the nurtured unit shows its latest constraints for them (also when the rotation
    was set after they were saved), and refreshes its copy from it before each change."""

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

    def _linked_units(self, unit_id: UUID, month: str) -> dict[UUID, set[UUID]]:
        """The other units whose calendars hold some of the unit's staff members' constraints in `month`, each with
        those members: for a nurtured unit, the residents rotating into it, in their own unit and in any other nurtured
        unit they rotate into; for any other unit, its residents rotating into nurtured units."""
        linked: dict[UUID, set[UUID]] = defaultdict(set)
        rotating_in_by_unit: dict[UUID, set[UUID]] = {}

        def rotating_in(nurtured_unit_id: UUID) -> set[UUID]:
            if nurtured_unit_id not in rotating_in_by_unit:
                rotating_in_by_unit[nurtured_unit_id] = {
                    member.id for member in self.staff_service.get_rotational_residents(nurtured_unit_id, month)
                }
            return rotating_in_by_unit[nurtured_unit_id]

        def add_rotated_out(own_unit_id: UUID, member_ids: Optional[set[UUID]] = None) -> None:
            for member_id, nurtured_unit_ids in self.staff_service.get_rotated_out_units(own_unit_id, month).items():
                if member_ids is not None and member_id not in member_ids:
                    continue
                for nurtured_unit_id in nurtured_unit_ids - {unit_id}:
                    if member_id in rotating_in(nurtured_unit_id):
                        linked[nurtured_unit_id].add(member_id)

        residents_by_unit: dict[UUID, set[UUID]] = defaultdict(set)
        for member in self.staff_service.get_rotational_residents(unit_id, month):
            residents_by_unit[member.unit_id].add(member.id)
        for own_unit_id, member_ids in residents_by_unit.items():
            linked[own_unit_id] |= member_ids
            add_rotated_out(own_unit_id, member_ids)
        add_rotated_out(unit_id)
        return dict(linked)

    def _copy_members_constraints(
        self, unit_id: UUID, month: str, member_ids: set[UUID], source_rows: list, created_by: Optional[UUID],
    ) -> None:
        """Makes the members' constraints in the unit's calendar those of `source_rows` (another unit's whole month):
        their constraint types, Friday ranks and which of them were pulled from their submissions. Everyone else's
        stay. Saves a new version only when something changed."""
        def split(row: Any) -> tuple[list[UUID], list[UUID], dict[UUID, int], list[UUID], list[UUID], dict[UUID, int]]:
            ranks = {UUID(str(i)): rank for i, rank in (row.staff_member_ranks or {}).items()}
            return (
                [i for i in row.staff_member_ids if i not in member_ids],
                [i for i in row.submitted_staff_member_ids if i not in member_ids],
                {i: rank for i, rank in ranks.items() if i not in member_ids},
                [i for i in row.staff_member_ids if i in member_ids],
                [i for i in row.submitted_staff_member_ids if i in member_ids],
                {i: rank for i, rank in ranks.items() if i in member_ids},
            )

        def frozen(staff: list[UUID], submitted: list[UUID], ranks: dict[UUID, int]) -> tuple:
            return frozenset(staff), frozenset(submitted), frozenset(ranks.items())

        existing = self.repository.get_by_month(unit_id, month)
        state: dict[ConstraintKey, tuple[list[UUID], list[UUID], dict[UUID, int]]] = {}
        before: dict[ConstraintKey, tuple] = {}
        for row in existing:
            others, others_submitted, others_ranks, mine, mine_submitted, mine_ranks = split(row)
            key = (row.type_id, row.date)
            state[key] = (others, others_submitted, others_ranks)
            before[key] = frozen(others + mine, others_submitted + mine_submitted, {**others_ranks, **mine_ranks})
        for row in source_rows:
            _, _, _, mine, mine_submitted, mine_ranks = split(row)
            if not mine and not mine_submitted:
                continue
            staff, submitted, ranks = state.setdefault((row.type_id, row.date), ([], [], {}))
            staff += [i for i in mine if i not in staff]
            submitted += [i for i in mine_submitted if i not in submitted]
            ranks.update(mine_ranks)
        if before == {key: frozen(*value) for key, value in state.items()}:
            return

        # A complete snapshot: each existing key is kept (emptied if need be), so its submission history stays.
        entries = [
            ConstraintEntry(
                type_id=type_id, date=entry_date, staff_member_ids=staff,
                staff_member_ranks={i: rank for i, rank in ranks.items() if i in staff} if type_id is None else {},
            )
            for (type_id, entry_date), (staff, _, ranks) in state.items()
        ]
        self.repository.save_entries_snapshot(
            unit_id, month, entries, created_by, carry_forward_untouched=False,
            submitted_staff_member_ids_by_key={key: submitted for key, (_, submitted, _) in state.items()},
        )
        logger.info(
            "Copied the constraints of %d rotating staff members into unit_id=%s (month=%s) by %s",
            len(member_ids), unit_id, month, get_current_user_label(),
        )

    def _rotating_in_by_unit(self, unit_id: UUID, month: str) -> dict[UUID, set[UUID]]:
        """In a nurtured unit, the residents rotating into it in `month`, by their own unit. Empty for any other
        unit."""
        by_unit: dict[UUID, set[UUID]] = defaultdict(set)
        for member in self.staff_service.get_rotational_residents(unit_id, month):
            by_unit[member.unit_id].add(member.id)
        return dict(by_unit)

    def _refresh_rotating_in(self, unit_id: UUID, month: str, created_by: Optional[UUID]) -> None:
        """Brings the unit's copy of the constraints of the residents rotating into it up to date with their own units'
        calendars, before the unit changes its month."""
        for own_unit_id, member_ids in self._rotating_in_by_unit(unit_id, month).items():
            own_rows = self.repository.get_by_month(own_unit_id, month)
            self._copy_members_constraints(unit_id, month, member_ids, own_rows, created_by)

    def _with_rotating_in(self, unit_id: UUID, month: str, rows: list) -> list:
        """The unit's current calendar rows, with the constraints of the residents rotating into it as their own units'
        calendars hold them now. Rows taken from there carry the unit's version. Those it holds of other units'
        residents who don't rotate into it this month (copies kept from a rotation since changed) aren't shown."""
        by_unit = self._rotating_in_by_unit(unit_id, month)
        own_member_ids = {member.id for member in self.staff_service.get_all_members(unit_id)}
        listed_ids = {i for row in rows for i in [*row.staff_member_ids, *row.submitted_staff_member_ids]}
        if not by_unit and listed_ids <= own_member_ids:
            return rows
        rotating_ids: set[UUID] = set().union(*by_unit.values()) if by_unit else set()
        version = rows[0].version if rows else (self.repository.get_current_version(unit_id, month) or 0)
        merged: dict[ConstraintKey, dict] = {}

        def add(row: Any, member_ids: set[UUID], as_own_row: bool) -> None:
            held = [i for i in row.staff_member_ids if i in member_ids]
            submitted = [i for i in row.submitted_staff_member_ids if i in member_ids]
            ranks = {key: rank for key, rank in (row.staff_member_ranks or {}).items() if UUID(str(key)) in member_ids}
            key = (row.type_id, row.date)
            if key in merged:
                target = merged[key]
                target["staff_member_ids"] += [i for i in held if i not in target["staff_member_ids"]]
                target["submitted_staff_member_ids"] += [
                    i for i in submitted if i not in target["submitted_staff_member_ids"]
                ]
                target["staff_member_ranks"].update(ranks)
            elif as_own_row or held or submitted:
                merged[key] = {
                    "id": row.id, "unit_id": unit_id, "type_id": row.type_id, "date": row.date,
                    "staff_member_ids": held, "submitted_staff_member_ids": submitted, "staff_member_ranks": ranks,
                    "version": version, "created_at": row.created_at, "created_by": row.created_by,
                }

        for row in rows:
            add(row, own_member_ids - rotating_ids, as_own_row=True)
        for own_unit_id, member_ids in by_unit.items():
            for row in self.repository.get_by_month(own_unit_id, month):
                add(row, member_ids, as_own_row=False)
        return sorted(merged.values(), key=lambda row: (row["date"], row["type_id"] is not None, row["type_id"] or 0))

    def _sync_linked_units(self, unit_id: UUID, month: str, rows: list, created_by: Optional[UUID]) -> None:
        """Copies the unit's month (`rows`, as just saved) of the staff members it shares with other units to theirs."""
        for linked_unit_id, member_ids in self._linked_units(unit_id, month).items():
            self._copy_members_constraints(linked_unit_id, month, member_ids, rows, created_by)

    def _submissions(self, unit_id: UUID, month: str) -> list:
        """The month's submissions of the unit's staff and of the residents rotating into it, who submit in their own
        units."""
        submissions = list(self.submission_repository.get_by_unit_month(unit_id, month))
        for own_unit_id, member_ids in self._rotating_in_by_unit(unit_id, month).items():
            submissions += [
                s for s in self.submission_repository.get_by_unit_month(own_unit_id, month)
                if s.staff_member_id in member_ids
            ]
        return submissions

    def get_monthly_constraints(self, unit_id: UUID, month: str, version: int | None = None):
        """The month's constraints — a past `version` as the unit saved it, else the latest (see the class) — and the
        comments of whoever submits for it."""
        if version is not None:
            rows = self.repository.get_by_version_id(unit_id, month, version)
        else:
            rows = self._with_rotating_in(unit_id, month, self.repository.get_by_month(unit_id, month))
        return {"constraints": rows, "user_comments": self.get_users_comments(self._submissions(unit_id, month))}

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

        # In a nurtured unit, the residents rotating into it that month take constraints there too (and in their units).
        existing_staff_ids = self.staff_service.get_unit_member_ids(list(staff_ids), unit_id, month)
        if staff_ids - existing_staff_ids:
            raise ValueError("Staff member not found")

        # The dates the save leaves out are carried forward: first bring the rotating residents' ones up to date.
        self._refresh_rotating_in(unit_id, month, created_by)
        rows = self.repository.save_entries_snapshot(unit_id, month, data.entries, created_by)
        logger.info(
            "Saved monthly constraints snapshot: %d entries (unit_id=%s, month=%s) by %s",
            len(rows), unit_id, month, get_current_user_label(),
        )
        self._sync_linked_units(unit_id, month, rows, created_by)
        return self._with_rotating_in(unit_id, month, rows)

    def pull_member_submissions(self, unit_id: UUID, month: str, created_by: Optional[UUID]):
        """Processes every staff member's `staff_member_submissions` rows
        (the ones carrying a constraint_type_id or a Friday rank) for this
        unit+month into the official `constraints` calendar: of its own staff
        and of the residents rotating into it, who submit in their own units."""
        submissions = self._submissions(unit_id, month)
        self._refresh_rotating_in(unit_id, month, created_by)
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
        self._sync_linked_units(unit_id, month, rows, created_by)
        logger.info(
            "Pulled %d submission-derived entries into constraints (unit_id=%s, month=%s) by %s",
            len(rows), unit_id, month, get_current_user_label(),
        )
        return {"constraints": self._with_rotating_in(unit_id, month, rows), "user_comments": user_comments}
