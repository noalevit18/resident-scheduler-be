"""Which stations a holiday has: the holiday ones, also when it falls on a Friday."""
from datetime import date
from types import SimpleNamespace
from typing import Any

from app.models.models import RecurrenceType, SpecialDateType
from app.services.schedule_station_sync import is_version_active_on_date

FRIDAY = date(2026, 12, 25)
SATURDAY = date(2026, 12, 26)


def version(**overrides: Any) -> Any:
    return SimpleNamespace(**{
        "is_retired": False, "recurrence_type": RecurrenceType.WEEKLY, "recurrence_base_date": None,
        "recurrence_interval": None, "active_days": [], "active_on_sabbatical": False, "active_on_half_day": False,
        **overrides,
    })


def test_a_holiday_on_a_friday_has_the_holiday_stations_not_fridays() -> None:
    holiday = {FRIDAY: SpecialDateType.SABBATICAL}
    assert not is_version_active_on_date(version(active_days=[5]), FRIDAY, holiday)
    assert is_version_active_on_date(version(active_on_sabbatical=True), FRIDAY, holiday)


def test_a_holiday_on_a_saturday_and_a_half_day_on_a_friday_keep_their_days_stations() -> None:
    special = {SATURDAY: SpecialDateType.SABBATICAL, FRIDAY: SpecialDateType.PARTIAL_DAY}
    assert is_version_active_on_date(version(active_days=[6]), SATURDAY, special)
    assert not is_version_active_on_date(version(active_on_sabbatical=True), SATURDAY, special)
    assert is_version_active_on_date(version(active_days=[5]), FRIDAY, special)
