import logging
from datetime import date
from uuid import UUID

from app.repositories.on_call_shift_repository import month_bounds
from app.schemas.schemas import AiConstraintParseResponse, ConstraintEntry
from app.services.constraint_service import ConstraintService
from app.services.llm.client import LlmClient
from app.services.llm.errors import llm_invalid_output
from app.services.llm.prompts import constraint_parsing
from app.services.llm.prompts.constraint_parsing import LlmConstraintParseOutput
from app.services.llm.tools import SchedulingDataReader, month_calendar, validate_month
from app.context import get_current_user_label

logger = logging.getLogger(__name__)


class AiConstraintService:
    """Turns an admin's free-text note into a constraints draft. Nothing is
    saved here; the admin confirms the draft through the constraints editor."""

    def __init__(self, llm: LlmClient, constraint_service: ConstraintService):
        self.llm = llm
        self.constraint_service = constraint_service

    def parse(self, reader: SchedulingDataReader, month: str, text: str) -> AiConstraintParseResponse:
        validate_month(month)
        pseudonymizer = reader.pseudonymizer
        constraint_types = reader.constraint_types()
        content = constraint_parsing.build_user_content(
            month=month,
            calendar_days=month_calendar(month),
            special_dates=reader.special_dates(month),
            constraint_types=constraint_types,
            residents=pseudonymizer.aliases,
            note=pseudonymizer.pseudonymize_text(text),
        )
        output = self.llm.parse(
            feature="constraint_parse",
            system=constraint_parsing.SYSTEM_PROMPT,
            messages=[{"role": "user", "content": content}],
            output_model=LlmConstraintParseOutput,
            effort="low",
            max_tokens=8000,
        )
        entries = self._to_entries(output, reader, month, {t["id"] for t in constraint_types})
        try:
            self.constraint_service.validate_entries(reader.scope.unit_id, month, reader.scope.account_id, entries)
        except ValueError as e:
            logger.error("AI constraint draft failed validation (unit_id=%s, month=%s): %s", reader.scope.unit_id, month, e)
            raise llm_invalid_output() from e
        logger.info(
            "Parsed free-text constraints into %d draft entries (unit_id=%s, month=%s) by %s",
            len(entries), reader.scope.unit_id, month, get_current_user_label(),
        )
        return AiConstraintParseResponse(
            entries=entries,
            unresolved=[pseudonymizer.restore_text(note) for note in output.unresolved],
        )

    @staticmethod
    def _to_entries(
        output: LlmConstraintParseOutput, reader: SchedulingDataReader, month: str, type_ids: set[int],
    ) -> list[ConstraintEntry]:
        start, end = month_bounds(month)
        merged: dict[tuple[int, date], list[UUID]] = {}
        dropped = 0
        for item in output.items:
            if item.constraint_type_id not in type_ids:
                dropped += 1
                continue
            staff_ids = []
            for alias in item.resident_aliases:
                staff_id = reader.pseudonymizer.staff_id(alias)
                if staff_id is None:
                    dropped += 1
                elif staff_id not in staff_ids:
                    staff_ids.append(staff_id)
            for raw_date in item.dates:
                try:
                    entry_date = date.fromisoformat(raw_date)
                except ValueError:
                    dropped += 1
                    continue
                if not start <= entry_date < end:
                    dropped += 1
                    continue
                target = merged.setdefault((item.constraint_type_id, entry_date), [])
                target.extend(staff_id for staff_id in staff_ids if staff_id not in target)
        if dropped:
            logger.warning("Dropped %d invalid parts of an AI constraint draft (unit_id=%s)", dropped, reader.scope.unit_id)
        return [
            ConstraintEntry(type_id=type_id, date=entry_date, staff_member_ids=staff_ids)
            for (type_id, entry_date), staff_ids in sorted(merged.items(), key=lambda item: (item[0][1], item[0][0]))
            if staff_ids
        ]
