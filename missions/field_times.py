"""Conflicts: the latest edit wins, field by field.

Each shared row keeps `field_times`, a map of column -> edit time (client ms). An upload writes a
column only if its edit time is at least the column's stored time; older values are dropped.
"""


def edit_time(data: dict, now_ms: int) -> int:
    """An operation's edit time: its `updated_at` (else `created_at`, else the server's clock),
    clamped to the server's clock so a phone set in the future can't win forever."""
    at = data.get("updated_at")
    if at is None:
        at = data.get("created_at")
    if at is None:
        return now_ms
    return min(at, now_ms)


def create_time(data: dict, now_ms: int) -> int:
    """When a row was made: its `created_at`, clamped to the server's clock. Dates a row's
    "created" event; its field times still come from `edit_time` (a first copy sends a row
    edited after it was made as one PUT)."""
    at = data.get("created_at")
    if at is None:
        return edit_time(data, now_ms)
    return min(at, now_ms)


def _has_updated_at(row) -> bool:
    return any(field.name == "updated_at" for field in row._meta.concrete_fields)


def apply_fields(row, values: dict, at: int) -> list[str]:
    """Set each column in `values` whose stored time is at most `at`, recording `at` for it.

    Columns that lose keep their value and their time. `row.updated_at` (when the model has it)
    becomes the newest of the column times. Returns the columns written, in `values` order.
    Doesn't save the row."""
    times = dict(row.field_times or {})
    written = []
    for column, value in values.items():
        stored = times.get(column)
        if stored is not None and stored > at:
            continue
        setattr(row, column, value)
        times[column] = at
        written.append(column)
    row.field_times = times
    if times and _has_updated_at(row):
        row.updated_at = max(times.values())
    return written
