"""Week templates: a named standard week, applied to a range of plan weeks.

A template day is either "set" (write kind, km, note and gym focus) or "keep" (leave that plan day alone).
Race days in the plan are never written. Unticked weeks fill only empty days; ticked weeks overwrite every
"set" day. Preview and apply both call `plan_changes`, so the preview is exactly what apply will do.

No web code in here (see main.py for the routes). Every function takes `(conn, uid, ...)` and scopes by user_id.
"""

from __future__ import annotations

import sqlite3
from datetime import date

from .classify import KIND_LABEL, NO_DISTANCE_KINDS, STRENGTH_FOCUS
from .db import blank_days

SCALE_MIN, SCALE_MAX = -50, 50
DOW_LABELS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
BLANK_DAY = {"kind": "rest", "distance_km": 0.0, "note": "", "strength_focus": ""}
TEMPLATE_KINDS = [(k, label) for k, label in KIND_LABEL.items() if k != "race"]


class TemplateError(Exception):
    """A problem the person can fix; the message is safe to show them."""


def scale_km(km: float, pct: int) -> float:
    """Scale a run distance to the nearest 0.5 km. Zero stays zero."""
    km = float(km or 0)
    if km <= 0:
        return 0.0
    return round(km * (1 + pct / 100) * 2) / 2


def parse_pct(value) -> int:
    if isinstance(value, bool) or value is None:
        raise TemplateError("Scale must be a whole number from -50 to 50")
    if isinstance(value, int):
        pct = value
    elif isinstance(value, float):
        if not value.is_integer():
            raise TemplateError("Scale must be a whole number from -50 to 50")
        pct = int(value)
    else:
        text = str(value).strip()
        if text == "":
            pct = 0
        else:
            try:
                number = float(text)
            except ValueError:
                raise TemplateError("Scale must be a whole number from -50 to 50") from None
            if not number.is_integer():
                raise TemplateError("Scale must be a whole number from -50 to 50")
            pct = int(number)
    if pct < SCALE_MIN or pct > SCALE_MAX:
        raise TemplateError("Scale must be a whole number from -50 to 50")
    return pct


def parse_monday(value: str) -> str:
    try:
        day = date.fromisoformat(str(value).strip())
    except ValueError:
        raise TemplateError("Dates must look like 2027-02-21") from None
    if day.weekday() != 0:
        raise TemplateError("Plan weeks start on Monday")
    return day.isoformat()


def _clean_name(name: str) -> str:
    name = (name or "").strip()
    if not name:
        raise TemplateError("Give the template a name")
    return name


def list_templates(conn: sqlite3.Connection, uid: int) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM week_templates WHERE user_id = ? ORDER BY name COLLATE NOCASE, id", (uid,)
    )]


def get_template(conn: sqlite3.Connection, uid: int, tid: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM week_templates WHERE user_id = ? AND id = ?", (uid, tid)
    ).fetchone()
    return dict(row) if row else None


def template_days(conn: sqlite3.Connection, uid: int, tid: int) -> list[dict]:
    if get_template(conn, uid, tid) is None:
        return []
    return [dict(r) for r in conn.execute(
        "SELECT * FROM week_template_days WHERE user_id = ? AND template_id = ? ORDER BY dow", (uid, tid)
    )]


def _insert_blank_days(conn: sqlite3.Connection, uid: int, tid: int) -> None:
    for dow in range(7):
        conn.execute(
            "INSERT OR IGNORE INTO week_template_days(user_id, template_id, dow) VALUES(?, ?, ?)",
            (uid, tid, dow),
        )


def create_template(conn: sqlite3.Connection, uid: int, name: str, from_week: str | None = None) -> int:
    name = _clean_name(name)
    try:
        tid = conn.execute(
            "INSERT INTO week_templates(user_id, name) VALUES(?, ?)", (uid, name)
        ).lastrowid
    except sqlite3.IntegrityError:
        raise TemplateError("You already have a template with that name") from None
    if from_week:
        week = conn.execute(
            "SELECT 1 FROM plan_weeks WHERE user_id = ? AND week_start = ?", (uid, from_week)
        ).fetchone()
        if week is None:
            conn.execute("DELETE FROM week_templates WHERE user_id = ? AND id = ?", (uid, tid))
            raise TemplateError("No such plan week")
        planned = {
            r["dow"]: r
            for r in conn.execute(
                "SELECT * FROM plan_days WHERE user_id = ? AND week_start = ?", (uid, from_week)
            )
        }
        for dow in range(7):
            day = planned.get(dow)
            if day is None:
                conn.execute(
                    "INSERT INTO week_template_days(user_id, template_id, dow) VALUES(?, ?, ?)",
                    (uid, tid, dow),
                )
                continue
            race = day["kind"] == "race"
            conn.execute(
                "INSERT INTO week_template_days(user_id, template_id, dow, mode, kind, distance_km, note, strength_focus) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    uid, tid, dow,
                    "keep" if race else "set",
                    "rest" if race else day["kind"],
                    0 if race else day["distance_km"],
                    "" if race else day["note"],
                    "" if race else day["strength_focus"],
                ),
            )
    else:
        _insert_blank_days(conn, uid, tid)
    return tid


def duplicate_template(conn: sqlite3.Connection, uid: int, tid: int) -> int | None:
    src = get_template(conn, uid, tid)
    if src is None:
        return None
    base = src["name"]
    name = f"{base} (copy)"
    n = 2
    while conn.execute(
        "SELECT 1 FROM week_templates WHERE user_id = ? AND name = ?", (uid, name)
    ).fetchone():
        name = f"{base} (copy {n})"
        n += 1
    new_id = create_template(conn, uid, name)
    conn.execute(
        "UPDATE week_templates SET notes = ? WHERE user_id = ? AND id = ?",
        (src["notes"], uid, new_id),
    )
    for day in template_days(conn, uid, tid):
        conn.execute(
            "UPDATE week_template_days SET mode = ?, kind = ?, distance_km = ?, note = ?, strength_focus = ? "
            "WHERE user_id = ? AND template_id = ? AND dow = ?",
            (day["mode"], day["kind"], day["distance_km"], day["note"], day["strength_focus"], uid, new_id, day["dow"]),
        )
    return new_id


def rename_template(conn: sqlite3.Connection, uid: int, tid: int, name: str, notes: str | None = None) -> bool:
    if get_template(conn, uid, tid) is None:
        return False
    name = _clean_name(name)
    try:
        if notes is None:
            conn.execute(
                "UPDATE week_templates SET name = ? WHERE user_id = ? AND id = ?", (name, uid, tid)
            )
        else:
            conn.execute(
                "UPDATE week_templates SET name = ?, notes = ? WHERE user_id = ? AND id = ?",
                (name, notes.strip(), uid, tid),
            )
    except sqlite3.IntegrityError:
        raise TemplateError("You already have a template with that name") from None
    return True


def delete_template(conn: sqlite3.Connection, uid: int, tid: int) -> bool:
    deleted = conn.execute(
        "DELETE FROM week_templates WHERE user_id = ? AND id = ?", (uid, tid)
    ).rowcount
    return bool(deleted)


def save_template_day(
    conn: sqlite3.Connection, uid: int, tid: int, dow: int,
    mode: str, kind: str, km, note: str, focus: str,
) -> bool | None:
    """Save one template day. Returns True if distance was forced to 0, False if saved, None if missing."""
    if get_template(conn, uid, tid) is None:
        return None
    if not (0 <= dow <= 6):
        return None
    if mode not in ("set", "keep"):
        raise TemplateError("Mode must be set or keep")
    if kind not in KIND_LABEL or kind == "race":
        raise TemplateError("Unknown workout type")
    try:
        distance = max(0.0, float(km)) if str(km).strip() else 0.0
    except (TypeError, ValueError):
        distance = 0.0
    forced_zero = kind in NO_DISTANCE_KINDS
    if forced_zero:
        distance = 0.0
    focus = focus if focus in STRENGTH_FOCUS else ""
    conn.execute(
        "UPDATE week_template_days SET mode = ?, kind = ?, distance_km = ?, note = ?, strength_focus = ? "
        "WHERE user_id = ? AND template_id = ? AND dow = ?",
        (mode, kind, distance, (note or "").strip(), focus, uid, tid, dow),
    )
    return forced_zero


def _empty_plan_day(day: dict) -> bool:
    return (
        day["kind"] == "rest"
        and not day["distance_km"]
        and not day["note"]
        and not day["strength_focus"]
    )


def _plan_days(conn: sqlite3.Connection, uid: int, week_start: str) -> dict[int, dict]:
    rows = {
        r["dow"]: dict(r)
        for r in conn.execute(
            "SELECT * FROM plan_days WHERE user_id = ? AND week_start = ?", (uid, week_start)
        )
    }
    return {dow: rows.get(dow) or dict(BLANK_DAY) for dow in range(7)}


def _decide(template_day: dict, plan_day: dict, ticked: bool, pct: int) -> dict:
    before = {
        "kind": plan_day["kind"],
        "distance_km": plan_day["distance_km"],
        "note": plan_day["note"],
        "strength_focus": plan_day["strength_focus"],
    }
    scaled = scale_km(template_day["distance_km"], pct) if template_day["distance_km"] else 0.0
    written = {
        "kind": template_day["kind"],
        "distance_km": scaled,
        "note": template_day["note"],
        "strength_focus": template_day["strength_focus"],
    }
    if template_day["mode"] == "keep":
        action = "skip-keep"
    elif plan_day["kind"] == "race":
        action = "skip-race"
    elif _empty_plan_day(plan_day):
        action = "fill"
    elif ticked:
        action = "overwrite"
    else:
        action = "skip-planned"
    after = written if action in ("fill", "overwrite") else before
    return {
        "dow": template_day["dow"],
        "action": action,
        "before": before,
        **after,
        "label": DOW_LABELS[template_day["dow"]],
    }


def _summary(days: list[dict]) -> str:
    set_days = [d for d in days if d["action"] != "skip-keep"]
    filled = [d for d in days if d["action"] == "fill"]
    overwritten = [d for d in days if d["action"] == "overwrite"]
    planned = [d for d in days if d["action"] == "skip-planned"]
    races = [d for d in days if d["action"] == "skip-race"]
    keeps = [d for d in days if d["action"] == "skip-keep"]
    parts = []
    writable = len(set_days) - len(races)
    if overwritten:
        parts.append(f"{len(overwritten)} of {writable} days overwritten")
    elif planned:
        parts.append(f"{len(planned)} of {writable} days already planned: tick to overwrite")
    elif filled and writable:
        parts.append(f"all {len(filled)} days filled" if len(filled) == writable else f"{len(filled)} days filled")
    elif writable == 0 and not races:
        parts.append("nothing to write")
    for d in races:
        parts.append(f"race on {d['label']}: kept")
    for d in keeps:
        parts.append(f"{d['label']} kept")
    return "; ".join(parts) if parts else "no change"


def plan_changes(
    conn: sqlite3.Connection, uid: int, tid: int,
    from_week: str, to_week: str, pct, overwrite: set[str] | None = None,
) -> list[dict] | None:
    """What apply would do. Returns None if the template is not this user's. Writes nothing."""
    if get_template(conn, uid, tid) is None:
        return None
    pct = parse_pct(pct)
    from_week = parse_monday(from_week)
    to_week = parse_monday(to_week)
    if from_week > to_week:
        raise TemplateError("The start week must be on or before the end week")
    ticks = set(overwrite or [])
    tpl_days = template_days(conn, uid, tid)
    weeks = []
    for wk in conn.execute(
        "SELECT * FROM plan_weeks WHERE user_id = ? AND week_start >= ? AND week_start <= ? ORDER BY week_start",
        (uid, from_week, to_week),
    ):
        planned = _plan_days(conn, uid, wk["week_start"])
        ticked = wk["week_start"] in ticks
        days = [_decide(td, planned[td["dow"]], ticked, pct) for td in tpl_days]
        km_before = sum(planned[d]["distance_km"] for d in range(7))
        km_after = 0.0
        by_dow = {d["dow"]: d for d in days}
        for dow in range(7):
            if dow in by_dow and by_dow[dow]["action"] in ("fill", "overwrite"):
                km_after += by_dow[dow]["distance_km"]
            else:
                km_after += planned[dow]["distance_km"]
        weeks.append({
            "week_start": wk["week_start"],
            "week_no": wk["week_no"],
            "conflicts": any(d["action"] == "skip-planned" for d in days),
            "planned_km_before": km_before,
            "planned_km_after": km_after,
            "days": days,
            "summary": _summary(days),
            "ticked": ticked,
        })
    return weeks


def apply_template(
    conn: sqlite3.Connection, uid: int, tid: int,
    from_week: str, to_week: str, pct, overwrite: set[str] | None = None,
) -> dict | None:
    """Write the template onto existing plan weeks. Returns counts, or None if the template is missing."""
    preview = plan_changes(conn, uid, tid, from_week, to_week, pct, overwrite)
    if preview is None:
        return None
    for week in preview:
        blank_days(conn, uid, week["week_start"])
    changes = plan_changes(conn, uid, tid, from_week, to_week, pct, overwrite)
    weeks_touched = 0
    days_written = 0
    for week in changes:
        wrote = 0
        for day in week["days"]:
            if day["action"] not in ("fill", "overwrite"):
                continue
            conn.execute(
                "UPDATE plan_days SET kind = ?, distance_km = ?, note = ?, strength_focus = ? "
                "WHERE user_id = ? AND week_start = ? AND dow = ?",
                (day["kind"], day["distance_km"], day["note"], day["strength_focus"],
                 uid, week["week_start"], day["dow"]),
            )
            wrote += 1
        if wrote:
            weeks_touched += 1
            days_written += wrote
    return {"weeks_touched": weeks_touched, "days_written": days_written}
