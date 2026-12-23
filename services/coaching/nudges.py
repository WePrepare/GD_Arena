"""Private hints in practice mode (FR-14). Decided in code; never in assessed mode."""

import re

SILENT_SECONDS = 40.0
GAP_SECONDS = 30.0  # never more than one hint in this long


def nudge(
    *,
    line: str,
    student_name: str,
    silent_for: float,
    since_last: float,
    assessed: bool,
) -> str | None:
    if assessed or since_last < GAP_SECONDS:
        return None
    first = (student_name or "").split()[0] if (student_name or "").split() else ""
    if first and re.search(rf"\b{re.escape(first)}\b", line, re.IGNORECASE):
        return "That was an opening for you. Even one sentence takes it."
    if line.rstrip().endswith("?"):
        return "A question is on the table. There is an opening now."
    if silent_for >= SILENT_SECONDS:
        return "You have been quiet for a while. Build on the last point."
    return None
