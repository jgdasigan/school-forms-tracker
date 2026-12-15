from collections.abc import Iterable


DEFAULT_SCHOOL_DAYS = {
    6: 20, 7: 20, 8: 20, 9: 20, 10: 20, 11: 20, 12: 20, 1: 18, 2: 18, 3: 20, 4: 5,
}
TOTAL_FIELDS = ("school_days", "days_present", "days_absent")


def sum_known(rows: Iterable[dict], field: str) -> int | None:
    values = [row[field] for row in rows if row.get(field) is not None]
    return sum(values) if values else None


def attendance_summary(
    term_rows: list[dict], manual_months: list[dict], workbook_months: list[dict],
) -> dict:
    by_term = {str(row["term"]): row for row in term_rows}
    months_by_term: dict[int, list[dict]] = {}
    for row in manual_months:
        months_by_term.setdefault(row["term"], []).append(row)
    by_term.update({
        str(term): {"term": term, **{field: sum_known(rows, field) for field in TOTAL_FIELDS}}
        for term, rows in months_by_term.items()
    })

    recorded_months = {str(row["month"]): row for row in workbook_months}
    for row in manual_months:
        month = str(row["month"])
        if row["days_present"] is None and month in recorded_months:
            present = recorded_months[month]["days_present"]
            row = {**row, "days_present": present, "days_absent": max(0, row["school_days"] - present)}
        recorded_months[month] = row
    if recorded_months or not term_rows:
        by_month = {
            str(month): {"month": month, "school_days": days}
            for month, days in DEFAULT_SCHOOL_DAYS.items()
        } | recorded_months
        annual = {
            "school_days": sum(row["school_days"] for row in by_month.values()),
            "days_present": sum_known(recorded_months.values(), "days_present"),
            "days_absent": sum_known(recorded_months.values(), "days_absent"),
        }
    else:
        # Older enrollments can have term totals with no month data to reconstruct.
        by_month = {}
        annual = {field: sum(row[field] for row in term_rows) for field in TOTAL_FIELDS}

    return {
        "default_school_days_by_month": DEFAULT_SCHOOL_DAYS,
        "attendance_by_month": by_month,
        "attendance_by_term": by_term,
        "attendance_totals": annual,
    }
