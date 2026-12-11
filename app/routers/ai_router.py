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
from app.routers.ai_scope import authorized_ai_scope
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
from app.services.llm.tools import SchedulingTools
from app.services.unit_service import UnitService

router = APIRouter(prefix="/ai", tags=["ai"])


def _validate_month(month: str) -> None:
    if not MONTH_PATTERN.match(month):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="month must be in YYYY-MM format")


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
    scope, _ = authorized_ai_scope(unit_id, current_user, authz, unit_service)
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
    scope, _ = authorized_ai_scope(unit_id, current_user, authz, unit_service)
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
    scope, _ = authorized_ai_scope(unit_id, current_user, authz, unit_service)
    return service.suggest(reader_factory(scope), month, data.instructions)
