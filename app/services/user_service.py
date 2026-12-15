import logging

from sqlalchemy.exc import IntegrityError

from app.repositories.user_repository import UserRepository
from app.services.unit_service import UnitService
from app.services.division_service import DivisionService
from app.schemas.schemas import User, UserResponse
from app.context import get_current_user_label
from typing import Optional
from uuid import UUID

logger = logging.getLogger(__name__)

class UserService:
    def __init__(
        self, repository: UserRepository, unit_service: Optional[UnitService] = None,
        division_service: Optional[DivisionService] = None,
    ):
        self.repository = repository
        self.unit_service = unit_service
        self.division_service = division_service

    def get_all_users(self, division_id: UUID):
        return self.repository.get_all(division_id)

    def get_user(self, user_id: UUID) -> Optional[UserResponse]:
        return self.repository.get_by_id(user_id)

    def create_user(self, data: User):
        data = data.model_copy(update={"email": data.email.lower()})
        user = self.repository.create(data)
        logger.info("Successfully created user email=%s", user.email)
        return user

    def update_user(self, user_id: UUID, division_id: UUID, user_data: dict):
        user = self.repository.update_user(user_id, division_id, user_data)
        if user:
            logger.info(
                "Updated user %s (division_id=%s, fields=%s) by %s",
                user_id, division_id, sorted(user_data), get_current_user_label(),
            )
        return user

    def login(self, firebase_uid: str | None, email: str):
        user = None

        if firebase_uid:
            user = self.repository.get_by_firebase_uid(firebase_uid)

        if not user:
            user = self.repository.get_by_email(email)
            if not user:
                raise ValueError("User not found")
            if firebase_uid and user.firebase_uid != firebase_uid:
                try:
                    updated = self.repository.set_firebase_uid(user.id, firebase_uid)
                    if updated:
                        user = updated
                        logger.info(
                            "Backfilled firebase_uid for user id=%s email=%s",
                            user.id, email,
                        )
                except IntegrityError:
                    self.repository.db.rollback()
                    user = self.repository.get_by_firebase_uid(firebase_uid)
                    if not user:
                        raise ValueError("User not found")

        if not user.is_active:
            raise ValueError("User is inactive")

        user_response = UserResponse.model_validate(user)
        
        if user.unit_id and self.unit_service:
            unit_data = self.unit_service.get_unit_details(user.unit_id)
            if unit_data:
                user_response.unit_name = unit_data.get("unit_name")
                user_response.division_name = unit_data.get("division_name")
                user_response.hospital_name = unit_data.get("hospital_name")
                user_response.account_id = unit_data.get("account_id")
        elif user.division_id and self.division_service:
            division_data = self.division_service.get_division_details(user.division_id)
            if division_data:
                user_response.division_name = division_data.get("division_name")
                user_response.hospital_name = division_data.get("hospital_name")
                user_response.account_id = division_data.get("account_id")

        logger.info("Successfully logged in user email=%s", user_response.email)
        return user_response

    def delete_user(self, user_id: UUID, division_id: UUID):
        name = self.repository.delete(user_id, division_id)
        logger.info("Deactivated user %s (division_id=%s) by %s", name or user_id, division_id, get_current_user_label())
        return True

    def get_logged_in_user(self, current_user: dict) -> Optional[UserResponse]:
        sub = current_user.get("sub")
        email = current_user.get("email")
        user = self.repository.get_by_firebase_uid(sub) if sub else None
        if not user and email:
            user = self.repository.get_by_email(email)
        return user

    def get_logged_in_user_id(self, current_user: dict) -> Optional[UUID]:
        """Same resolution as `get_logged_in_user`, returning just the id —
        used for best-effort audit metadata (created_by/updated_by), not an
        authorization gate."""
        user = self.get_logged_in_user(current_user)
        return user.id if user else None


