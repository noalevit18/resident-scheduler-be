import json
from typing import Any

from pydantic import BaseModel, Field

SYSTEM_PROMPT = """You convert a scheduling admin's free-text note into structured constraints for a hospital \
residents' on-call calendar.

You receive:
- The month and every date in it with its weekday, plus the month's special dates (holidays).
- The constraint types available (id, name, kind). "blocking" means the resident cannot be on call that day; \
"preference" is a wish.
- The residents, by alias only (R1, R2, ...). Names in the admin's note have already been replaced with these aliases.
- The admin's note, in Hebrew or English.

Produce one item per (constraint type, set of dates, set of residents) the note asks for:
- Use only constraint type ids and resident aliases from the lists you were given.
- Resolve weekdays, ranges ("first week", "every Tuesday", "from the 10th to the 14th") and holidays against the \
calendar you were given. Every date must be inside the month, in YYYY-MM-DD format.
- Pick the constraint type whose name best matches what the note describes. Use a blocking type when the note says \
someone cannot work, is away, or is on vacation, unless a more specific type name matches.
- If part of the note mentions a person who is not an alias, a type that does not exist, or a date outside the month, \
do not guess: put that part, quoted briefly, in "unresolved".
- Do not invent constraints the note does not ask for."""


class LlmConstraintItem(BaseModel):
    constraint_type_id: int
    dates: list[str] = Field(description="Dates in YYYY-MM-DD format, all inside the month")
    resident_aliases: list[str] = Field(description="Resident aliases such as R3")


class LlmConstraintParseOutput(BaseModel):
    items: list[LlmConstraintItem]
    unresolved: list[str] = Field(description="Short quotes of note parts that could not be mapped")


def build_user_content(
    month: str,
    calendar_days: list[dict[str, Any]],
    special_dates: list[dict[str, Any]],
    constraint_types: list[dict[str, Any]],
    residents: list[str],
    note: str,
) -> str:
    context = {
        "month": month,
        "calendar": calendar_days,
        "special_dates": special_dates,
        "constraint_types": constraint_types,
        "residents": residents,
    }
    return f"<context>\n{json.dumps(context, ensure_ascii=False)}\n</context>\n\n<note>\n{note}\n</note>"
