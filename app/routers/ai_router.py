from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse

from app.context import bind_current_user
from app.dependencies import (
    SchedulingReaderFactory,
    get_ai_assistant_service,
    get_ai_constraint_service,
    get_ai_roster_suggestion_service,
    get_authorization_service,
    get_scheduling_reader_factory,
    get_unit_service,
)
from app.repositories.on_call_shift_repository import MONTH_PATTERN
from app.schemas.schemas import (
    AiChatRequest,
    AiConstraintParseRequest,
    AiConstraintParseResponse,
    AiRosterSuggestionRequest,
    AiRosterSuggestionResponse,
)
from app.services.ai_assistant_service import AiAssistantService
from app.services.ai_constraint_service import AiConstraintService
from app.services.ai_roster_suggestion_service import AiRosterSuggestionService
from app.services.authorization_service import AuthorizationService
from app.services.llm.tools import SchedulingScope, SchedulingTools
from app.services.unit_service import UnitService

router = APIRouter(prefix="/ai", tags=["ai"])


def _validate_month(month: str) -> None:
    if not MONTH_PATTERN.match(month):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="month must be in YYYY-MM format")


def _authorized_scope(
    unit_id: UUID, current_user: dict, authz: AuthorizationService, unit_service: UnitService,
) -> SchedulingScope:
    """AI features read a whole unit's data, so they are admin-only, with the
    same unit scope as editing that unit's constraints and on-call roster."""
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_unit(user, unit_id)
    authz.require_admin_role(user)
    unit = unit_service.get_unit_details(unit_id)
    if not unit:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unit not found")
    return SchedulingScope(unit_id=unit_id, division_id=unit["division_id"], account_id=unit["account_id"])


@router.post("/constraints/parse", response_model=AiConstraintParseResponse)
def parse_constraints(
    unit_id: UUID, month: str, data: AiConstraintParseRequest,
    service: AiConstraintService = Depends(get_ai_constraint_service),
    reader_factory: SchedulingReaderFactory = Depends(get_scheduling_reader_factory),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    _validate_month(month)
    scope = _authorized_scope(unit_id, current_user, authz, unit_service)
    return service.parse(reader_factory(scope), month, data.text)


@router.post("/assistant/chat")
def assistant_chat(
    unit_id: UUID, data: AiChatRequest,
    service: AiAssistantService = Depends(get_ai_assistant_service),
    reader_factory: SchedulingReaderFactory = Depends(get_scheduling_reader_factory),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    scope = _authorized_scope(unit_id, current_user, authz, unit_service)
    tools = SchedulingTools(reader_factory(scope))
    return StreamingResponse(
        service.stream_chat(tools, data.messages, date.today()),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/onCall/suggest", response_model=AiRosterSuggestionResponse)
def suggest_on_call_roster(
    unit_id: UUID, month: str, data: AiRosterSuggestionRequest,
    service: AiRosterSuggestionService = Depends(get_ai_roster_suggestion_service),
    reader_factory: SchedulingReaderFactory = Depends(get_scheduling_reader_factory),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    _validate_month(month)
    scope = _authorized_scope(unit_id, current_user, authz, unit_service)
    return service.suggest(reader_factory(scope), month, data.instructions)
