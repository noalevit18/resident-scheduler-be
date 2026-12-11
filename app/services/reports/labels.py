"""Display labels for report files (CSV/Excel/PDF). The web UI translates the
same keys itself through he.json / en.json."""
from app.schemas.report_schemas import ReportLanguage

COLUMN_LABELS: dict[ReportLanguage, dict[str, str]] = {
    ReportLanguage.en: {
        "resident": "Resident",
        "station": "Station",
        "month": "Month",
        "weekday": "Weekday",
        "shifts": "On-call shifts",
        "weekend_shifts": "Weekend shifts",
        "friday_shifts": "Friday shifts",
        "saturday_shifts": "Saturday shifts",
        "holiday_shifts": "Holiday shifts",
        "blocking_constraints": "Blocking constraints",
        "want_requests": "On-call requests",
        "wants_fulfilled": "Requests fulfilled",
        "constraint_violations": "Shifts on blocked days",
    },
    ReportLanguage.he: {
        "resident": "מתמחה",
        "station": "עמדה",
        "month": "חודש",
        "weekday": "יום בשבוע",
        "shifts": "תורנויות",
        "weekend_shifts": "תורנויות סוף שבוע",
        "friday_shifts": "תורנויות שישי",
        "saturday_shifts": "תורנויות שבת",
        "holiday_shifts": "תורנויות חג",
        "blocking_constraints": "אילוצים חוסמים",
        "want_requests": "בקשות לתורנות",
        "wants_fulfilled": "בקשות שמומשו",
        "constraint_violations": "תורנויות בימים חסומים",
    },
}

# Monday first, matching date.weekday().
WEEKDAY_LABELS: dict[ReportLanguage, list[str]] = {
    ReportLanguage.en: ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
    ReportLanguage.he: ["שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת", "ראשון"],
}

PERIOD_LABEL: dict[ReportLanguage, str] = {
    ReportLanguage.en: "Period",
    ReportLanguage.he: "תקופה",
}

NO_STATION_LABEL = "—"
