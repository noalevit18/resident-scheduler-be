import json
from typing import Any, Optional

from pydantic import BaseModel, Field

SYSTEM_PROMPT = """You draft a month's on-call roster for one hospital unit. An admin reviews your draft before \
anything is saved, and the app checks it against the rules, so be accurate rather than complete.

You receive:
- The month's calendar with weekdays and special dates (holidays).
- The on-call stations this unit covers: id, name, residents needed per shift, distribution mode.
- The residents, by alias only (R1, R2, ...), with the station ids each is certified for this month \
(null = no certification data, treat as eligible for every station).
- Constraint types and the month's constraints. A "blocking" constraint means that resident must not be on call \
that date. "preference" constraints are wishes: preference 1 = wants that date, -1 = prefers not, 0 = informational. \
Friday-rank rows (constraint_type_id null) rank Fridays by preference, 1 = most wanted.
- The roster currently saved for the month, if any.
- Optional instructions from the admin.

Rules, in priority order:
1. Never assign a resident on a date they have a blocking constraint.
2. Assign a resident only to a station they are certified for (when certification data exists).
3. A resident covers at most one station per date.
4. Fill each station's required number of residents on each date where possible.
5. Spread shifts evenly: similar totals per resident, similar numbers of Fridays, Saturdays and holidays, and \
avoid giving a resident consecutive dates.
6. Honor preferences where the rules above allow.
7. Follow the admin's instructions unless they conflict with rules 1-3.

Return every assignment as (date, station_id, resident alias). Write a short rationale (a few sentences, in the \
language of the admin's instructions, Hebrew if none) covering how load was balanced and which gaps or trade-offs \
remain."""


class LlmRosterAssignment(BaseModel):
    date: str = Field(description="YYYY-MM-DD, inside the month")
    station_id: int
    resident_alias: str


class LlmRosterOutput(BaseModel):
    assignments: list[LlmRosterAssignment]
    rationale: str


def build_user_content(context: dict[str, Any], instructions: Optional[str]) -> str:
    text = f"<context>\n{json.dumps(context, ensure_ascii=False)}\n</context>"
    if instructions:
        text += f"\n\n<admin_instructions>\n{instructions}\n</admin_instructions>"
    return text
