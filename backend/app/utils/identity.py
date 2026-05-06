import re
from typing import Optional


_DEPT_PREFIXED_EMPLOYEE_ID = re.compile(r"^[A-Za-z]{2,6}(\d{3,})$")
_DIGITS_ONLY_EMPLOYEE_ID = re.compile(r"^(\d{3,})$")


def normalize_employee_id(value: Optional[str]) -> str:
    """Normalize employee IDs for identity/deduping.

    Current data sometimes stores department-prefixed IDs like "ECE123..." / "CPE123...".
    For scheduling integrity, treat these as the same person by canonicalizing to the
    numeric suffix when the input is strictly <letters><digits>.

    If the value doesn't match the known patterns, return an uppercased, trimmed value.
    """
    if value is None:
        return ""

    raw = str(value).strip()
    if not raw:
        return ""

    compact = raw.replace(" ", "")

    m = _DEPT_PREFIXED_EMPLOYEE_ID.fullmatch(compact)
    if m:
        return m.group(1)

    m = _DIGITS_ONLY_EMPLOYEE_ID.fullmatch(compact)
    if m:
        return m.group(1)

    return raw.upper()
