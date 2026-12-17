import re

from fastapi import HTTPException

YEAR_NAME = re.compile(r"(?:SY\s+)?([0-9]{4})\s*[-–—]\s*([0-9]{4})", re.IGNORECASE)


def parse_year_name(value: str) -> tuple[str, int]:
    match = YEAR_NAME.fullmatch(value.strip())
    if match is None or int(match[2]) != int(match[1]) + 1:
        raise HTTPException(422, "Use consecutive years, such as 2026-2027.")
    return f"{match[1]}-{match[2]}", int(match[1])
