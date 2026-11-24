import logging
from datetime import date
from typing import Optional
from uuid import UUID

from app.repositories.on_call_shift_repository import month_bounds
from app.schemas.schemas import AiRosterSuggestionResponse, AiViolation, AiViolationCode, OnCallShiftEntry
from app.services.llm.client import LlmClient
from app.services.llm.errors import llm_invalid_output
from app.services.llm.prompts import roster_suggestion
from app.services.llm.prompts.roster_suggestion import LlmRosterOutput
from app.services.llm.tools import SchedulingDataReader, month_calendar, validate_month
from app.services.on_call_shift_service import OnCallShiftService, OnCallStationDivisionMismatchError
from app.context import get_current_user_label

logger = logging.getLogger(__name__)


class AiRosterSuggestionService:
    """Drafts a month's on-call roster with the LLM, then checks it with
    deterministic rules. Nothing is saved; applying goes through PUT /onCall."""

    def __init__(self, llm: LlmClient, on_call_shift_service: OnCallShiftService):
        self.llm = llm
        self.on_call_shift_service = on_call_shift_service

    def suggest(self, reader: SchedulingDataReader, month: str, instructions: Optional[str]) -> AiRosterSuggestionResponse:
        validate_month(month)
        pseudonymizer = reader.pseudonymizer
        unit_station_ids = reader.unit_station_ids()
        context = {
            "month": month,
            "calendar": month_calendar(month),
            "special_dates": reader.special_dates(month),
            "stations": [station for station in reader.stations() if station["id"] in unit_station_ids],
            "residents": reader.staff(month),
            "constraint_types": reader.constraint_types(),
            "constraints": reader.constraints_month(month),
            "current_roster": reader.on_call_month(month),
        }
        output = self.llm.parse(
            feature="roster_suggestion",
            system=roster_suggestion.SYSTEM_PROMPT,
            messages=[{
                "role": "user",
                "content": roster_suggestion.build_user_content(
                    context, pseudonymizer.pseudonymize_text(instructions) if instructions else None,
                ),
            }],
            output_model=LlmRosterOutput,
            effort="high",
            max_tokens=64000,
        )
        entries, violations = self.build_draft(output, reader, month, unit_station_ids)
        try:
            self.on_call_shift_service.validate_entries(reader.scope.unit_id, reader.scope.division_id, month, entries)
        except (ValueError, OnCallStationDivisionMismatchError) as e:
            logger.error("AI roster draft failed validation (unit_id=%s, month=%s): %s", reader.scope.unit_id, month, e)
            raise llm_invalid_output() from e
        logger.info(
            "Generated on-call roster suggestion: %d dates, %d violations (unit_id=%s, month=%s) by %s",
            len(entries), len(violations), reader.scope.unit_id, month, get_current_user_label(),
        )
        return AiRosterSuggestionResponse(
            entries=entries, violations=violations, rationale=pseudonymizer.restore_text(output.rationale),
        )

    @staticmethod
    def build_draft(
        output: LlmRosterOutput, reader: SchedulingDataReader, month: str, unit_station_ids: set[int],
    ) -> tuple[list[OnCallShiftEntry], list[AiViolation]]:
        """Drops assignments that can't be applied or break a blocking
        constraint; keeps and flags the ones an admin may still accept."""
        start, end = month_bounds(month)
        known_station_ids = {station["id"] for station in reader.stations()}
        blocked = reader.blocked_dates_by_staff(month)
        by_date: dict[date, dict[UUID, int]] = {}
        violations: list[AiViolation] = []

        for assignment in output.assignments:
            try:
                shift_date = date.fromisoformat(assignment.date)
            except ValueError:
                shift_date = None
            if shift_date is None or not start <= shift_date < end:
                violations.append(AiViolation(code=AiViolationCode.date_outside_month, station_id=assignment.station_id, dropped=True))
                continue
            staff_id = reader.pseudonymizer.staff_id(assignment.resident_alias)
            if staff_id is None:
                violations.append(AiViolation(code=AiViolationCode.unknown_resident, date=shift_date, dropped=True))
                continue
            base = {"date": shift_date, "staff_member_id": staff_id, "station_id": assignment.station_id}
            if assignment.station_id not in known_station_ids:
                violations.append(AiViolation(code=AiViolationCode.unknown_station, dropped=True, **base))
                continue
            day = by_date.setdefault(shift_date, {})
            if staff_id in day:
                violations.append(AiViolation(code=AiViolationCode.duplicate_assignment, dropped=True, **base))
                continue
            if shift_date in blocked.get(staff_id, set()):
                violations.append(AiViolation(code=AiViolationCode.blocking_constraint, dropped=True, **base))
                continue
            day[staff_id] = assignment.station_id
            if assignment.station_id not in unit_station_ids:
                violations.append(AiViolation(code=AiViolationCode.station_not_covered, **base))
            certified = reader.certified_station_ids(staff_id, month)
            if certified is not None and assignment.station_id not in certified:
                violations.append(AiViolation(code=AiViolationCode.not_certified, **base))

        entries = [
            OnCallShiftEntry(date=shift_date, station_assignments=assignments)
            for shift_date, assignments in sorted(by_date.items())
            if assignments
        ]
        return entries, violations
