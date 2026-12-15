"""
The real API over a throwaway SQLite database seeded with one test user
("persona") per distinct role / unit / staff-record combination.

Used by resident-scheduler-fe's `npm run test:personas` and `npm run login-as`.
It needs no Firebase project and no Postgres, and it can never reach the
configured one: everything from .env that identifies them is overridden below,
before the app is imported. Every start begins with a freshly seeded database.

Not for deployment: it accepts unsigned login tokens. Serve it on 127.0.0.1 only.

Limits: SQLite stands in for Postgres, so this does not test the Alembic
migrations, row locking (SELECT ... FOR UPDATE) or Postgres-only constraints.

Usage (from the repo root):
    python -m uvicorn scripts.persona_server:app --host 127.0.0.1 --port 8100
"""
import os
import sqlite3
import tempfile
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

PROJECT_ID = "demo-personas"
DB_PATH = Path(os.environ.get("PERSONA_DB_PATH") or Path(tempfile.gettempdir()) / "resident-scheduler-personas.db")

# load_dotenv() never overrides variables that are already set, so these win over .env.
os.environ.update({
    "POSTGRES_USER": "unused", "POSTGRES_PASSWORD": "unused", "POSTGRES_HOST": "127.0.0.1",
    "POSTGRES_PORT": "1", "POSTGRES_DB_NAME": "unused",
    "GOOGLE_APPLICATION_CREDENTIALS": "", "FIREBASE_PROJECT_ID": PROJECT_ID,
    # Makes firebase_admin accept unsigned tokens; nothing has to listen there.
    "FIREBASE_AUTH_EMULATOR_HOST": "127.0.0.1:1",
    "LOG_TO_FILE": "false",
})

from sqlalchemy import ARRAY, JSON, DateTime, create_engine, event  # noqa: E402
from sqlalchemy.dialects.postgresql import JSONB, UUID as PgUUID  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from sqlalchemy.types import TypeDecorator  # noqa: E402

from app import database  # noqa: E402
from app.models.models import (  # noqa: E402
    Account, ConstraintType, ConstraintTypeKind, ConstraintTypeScope, Division, ExternalOnCallPhysician, StaffMember,
    StaffMemberSubmissionMetadata, StaffRole, StaffRotation, StaffType, SubmissionScope, Unit, UnitSchedulePermission,
    User, UserRole,
)


# --- SQLite in place of Postgres ---

class UtcDateTime(TypeDecorator):
    """timestamptz: SQLite drops the time zone, so values are stored in UTC and read back as UTC."""
    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: Optional[datetime], dialect: Any) -> Optional[datetime]:
        return value.astimezone(timezone.utc).replace(tzinfo=None) if value is not None and value.tzinfo else value

    def process_result_value(self, value: Optional[datetime], dialect: Any) -> Optional[datetime]:
        return value.replace(tzinfo=timezone.utc) if value is not None else None


class UuidList(TypeDecorator):
    """uuid[], kept as a JSON list."""
    impl = JSON
    cache_ok = True

    def process_bind_param(self, value: Optional[list[uuid.UUID]], dialect: Any) -> Optional[list[str]]:
        return [str(item) for item in value] if value is not None else None

    def process_result_value(self, value: Optional[list[str]], dialect: Any) -> Optional[list[uuid.UUID]]:
        return [uuid.UUID(item) for item in value] if value is not None else None


def _adapt_models_to_sqlite() -> None:
    for table in database.Base.metadata.tables.values():
        for column in table.columns:
            if isinstance(column.type, ARRAY):
                column.type = UuidList() if isinstance(column.type.item_type, PgUUID) else JSON()
                column.server_default = None  # '{}' is an empty array in Postgres only
            elif isinstance(column.type, JSONB):
                column.type = JSON()
            elif isinstance(column.type, DateTime) and column.type.timezone:
                column.type = UtcDateTime()
            if "gen_random_uuid" in str(getattr(column.server_default, "arg", "")):
                column.server_default = None  # see _assign_uuid
        for index in table.indexes:
            where = index.dialect_options["postgresql"]["where"]
            if where is not None:
                index.dialect_options["sqlite"]["where"] = where


def _split_part(value: Optional[str], separator: str, position: int) -> Optional[str]:
    if value is None:
        return None
    parts = value.split(separator)
    return parts[position - 1] if position <= len(parts) else ""


def _connect(connection: sqlite3.Connection, _record: Any) -> None:
    connection.create_function("split_part", 3, _split_part, deterministic=True)
    connection.create_function(
        "num_nonnulls", -1, lambda *values: sum(value is not None for value in values), deterministic=True,
    )
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA journal_mode=WAL")


def _assign_uuid(_mapper: Any, _connection: Any, target: Any) -> None:
    if hasattr(type(target), "id") and target.id is None and isinstance(target.__table__.c.id.type, PgUUID):
        target.id = uuid.uuid4()


def _create_database() -> None:
    for suffix in ("", "-wal", "-shm"):
        Path(f"{DB_PATH}{suffix}").unlink(missing_ok=True)
    _adapt_models_to_sqlite()
    engine = create_engine(f"sqlite:///{DB_PATH}", connect_args={"timeout": 30})
    event.listen(engine, "connect", _connect)
    event.listen(database.Base, "before_insert", _assign_uuid, propagate=True)
    database.Base.metadata.create_all(engine)
    database.engine = engine
    database.SessionLocal.configure(bind=engine)


# --- The personas ---

UNIT_KEYS = {"deptA": "Department A", "deptB": "Department B", "deptC": "Department C", "icu": "ICU"}
PERSONAS: dict[str, dict[str, Any]] = {}


def _month_key(day: date) -> str:
    return day.strftime("%Y-%m")


def _seed(db: Session) -> None:
    today = date.today()
    next_month = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
    months = [_month_key(today), _month_key(next_month)]

    account = Account(account_name="Personas", country="IL", hospital_name="Persona Hospital")
    db.add(account)
    db.flush()
    division = Division(account_id=account.id, name="Persona Division")
    other_division = Division(account_id=account.id, name="Other Division")
    db.add_all([division, other_division])
    db.flush()

    units = {
        key: Unit(
            division_id=division.id, name=name, active=True, is_nurtured=key == "icu", is_schedule_private=key == "deptB",
        )
        for key, name in UNIT_KEYS.items()
    }
    units["other"] = Unit(division_id=other_division.id, name="Other Division Unit", active=True)
    db.add_all(units.values())
    db.flush()
    # Department B is in privacy mode, and lets only Department C in.
    db.add(UnitSchedulePermission(unit_id=units["deptB"].id, permitted_unit_id=units["deptC"].id))
    rotation = StaffRotation(division_id=division.id, name="ICU rotation", unit_id=units["icu"].id)
    db.add(rotation)
    db.flush()

    def add_persona(
        key: str, about: str, role: UserRole, unit: Optional[str], staff_role: StaffRole = StaffRole.RESIDENT,
        home_division: Division = division,
    ) -> User:
        user = User(
            division_id=home_division.id, unit_id=units[unit].id if unit else None, name=key, email=f"{key}@example.com",
            firebase_uid=f"persona-{key}", role=role, staff_role=staff_role,
        )
        db.add(user)
        db.flush()
        PERSONAS[key] = {
            "key": key, "about": about, "uid": user.firebase_uid, "email": user.email, "name": user.name,
            "unit": unit, "role": role.value,
        }
        return user

    def add_staff(user: User, staff_type: StaffType = StaffType.RESIDENT, **fields: Any) -> None:
        db.add(StaffMember(
            user_id=user.id, unit_id=user.unit_id, name=user.name, staff_type=staff_type,
            month_rotation=fields.get("month_rotation", {}), month_certifications={}, month_on_call_certifications={},
            active_since="2020-01",
        ))

    attending = StaffRole.ATTENDING
    add_persona("owner", "Owner, no unit", UserRole.OWNER, None, attending)
    add_persona("division-admin", "Division admin, no unit", UserRole.DIVISION_ADMIN, None, attending)
    add_persona("admin-a", "Unit admin of Department A (regular)", UserRole.UNIT_ADMIN, "deptA", attending)
    add_persona("admin-b", "Unit admin of Department B (privacy mode)", UserRole.UNIT_ADMIN, "deptB", attending)
    add_persona("admin-c", "Unit admin of Department C (permitted to view B)", UserRole.UNIT_ADMIN, "deptC", attending)
    add_persona("admin-icu", "Unit admin of the ICU (nurtured)", UserRole.UNIT_ADMIN, "icu", attending)
    add_staff(add_persona("resident-a", "Resident of Department A", UserRole.USER, "deptA"))
    add_staff(add_persona("resident-b", "Resident of Department B", UserRole.USER, "deptB"))
    add_staff(
        add_persona("rotating-b", "Resident of Department B, in the ICU this month only", UserRole.USER, "deptB"),
        month_rotation={months[0]: [rotation.id], months[1]: []},
    )
    add_staff(
        add_persona("additional-a", "Additional staff of Department A", UserRole.USER, "deptA", attending),
        StaffType.ADDITIONAL,
    )
    external = add_persona(
        "external-b", "User of Department A, external on-call physician of B", UserRole.USER, "deptA", attending,
    )
    db.add(ExternalOnCallPhysician(
        unit_id=units["deptB"].id, name=external.name, user_id=external.id, activation_date=date(2020, 1, 1),
    ))
    add_persona("no-record-a", "User of Department A without a staff record", UserRole.USER, "deptA")
    add_persona("other-division-admin", "Unit admin in another division", UserRole.UNIT_ADMIN, "other", attending,
                other_division)

    db.add_all([
        ConstraintType(
            account_id=account.id, name="Vacation", kind=ConstraintTypeKind.BLOCKING, scope=scope,
            color={"bg": "#fee2e2", "text": "#991b1b", "border": "#fecaca", "is_custom": False},
        )
        for scope in ConstraintTypeScope
    ])
    opened_at = datetime.now(timezone.utc) - timedelta(days=1)
    db.add_all([
        StaffMemberSubmissionMetadata(
            unit_id=units[key].id, month=month, scope=scope, start_time=opened_at,
            end_time=opened_at + timedelta(days=30), pull_information={},
        )
        for key in UNIT_KEYS for month in months for scope in SubmissionScope
    ])
    db.commit()
    DIRECTORY.update({
        "divisionId": str(division.id), "accountId": str(account.id), "months": months,
        "units": {key: {"id": str(unit.id), "name": unit.name} for key, unit in units.items()},
        "personas": list(PERSONAS.values()),
    })


DIRECTORY: dict[str, Any] = {"projectId": PROJECT_ID}
_create_database()
with database.SessionLocal() as _db:
    _seed(_db)

from app.main import app  # noqa: E402


@app.get("/__personas")
def get_personas() -> dict[str, Any]:
    """Who can be logged in as, and the seeded units' ids."""
    return DIRECTORY
