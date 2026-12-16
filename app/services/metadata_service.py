from uuid import UUID

from app.repositories.metadata_repository import MetadataRepository

class MetadataService:
    def __init__(self, repository: MetadataRepository):
        self.repository = repository

    def get_division_metadata(self, division_id: UUID, hidden_schedule_unit_ids: set[UUID]) -> dict:
        """`hidden_schedule_unit_ids`: the units whose daily schedule the caller may not view."""
        units = self.repository.get_units(division_id=division_id)

        return {
            "units": {
                str(u.id): {
                    "name": u.name,
                    "active": u.active,
                    "mode": u.mode.value,
                    "on_call_color": u.on_call_color,
                    "is_nurtured": u.is_nurtured,
                    "min_rotational_residents": u.min_rotational_residents,
                    "is_schedule_visible": u.id not in hidden_schedule_unit_ids,
                }
                for u in units
            },
        }
