"""
Planner workouts -> Garmin Connect.

The Hybrid Week Planner writes workouts to the "Garmin Workouts" tab of the Sportdata sheet:

  Key | Date | Name | Steps | Status | Requested | Garmin ID | Sent | Message

  Key        planner key of the run (date + session code), one row per run
  Date       YYYY-MM-DD, the day the workout goes on in the Garmin calendar
  Steps      JSON: {"v": 1, "steps": [step | repeat, ...]}
               step   = {"k": "warm"|"run"|"rec"|"cool", "by": "time"|"dist"|"lap",
                         "v": seconds (time) or km (dist), "p": pace in s/km or null,
                         "b": half-width of the pace band in s/km (default 5), "note": text}
               repeat = {"rep": n, "steps": [step, ...]}
  Status     the planner sets "queued" (send or resend) or "delete"; this script sets
             "sent", "deleted" or "error"

For every queued row the script removes the workout it sent earlier for that run (if any), uploads the
new one as "Planner · <Name>" and schedules it on Date. The Garmin Connect app then shows it in the
calendar, from where it goes to the watch. Rows in any other status are left alone.
"""

import json
from datetime import date, datetime

TAB = "Garmin Workouts"
HEADERS = ["Key", "Date", "Name", "Steps", "Status", "Requested", "Garmin ID", "Sent", "Message"]
PREFIX = "Planner · "

STEP_TYPES = {
    "warm": {"stepTypeId": 1, "stepTypeKey": "warmup", "displayOrder": 1},
    "cool": {"stepTypeId": 2, "stepTypeKey": "cooldown", "displayOrder": 2},
    "run":  {"stepTypeId": 3, "stepTypeKey": "interval", "displayOrder": 3},
    "rec":  {"stepTypeId": 4, "stepTypeKey": "recovery", "displayOrder": 4},
}
END = {
    "lap":  {"conditionTypeId": 1, "conditionTypeKey": "lap.button", "displayOrder": 1, "displayable": True},
    "time": {"conditionTypeId": 2, "conditionTypeKey": "time", "displayOrder": 2, "displayable": True},
    "dist": {"conditionTypeId": 3, "conditionTypeKey": "distance", "displayOrder": 3, "displayable": True},
}
REPEAT_TYPE = {"stepTypeId": 6, "stepTypeKey": "repeat", "displayOrder": 6}
ITERATIONS = {"conditionTypeId": 7, "conditionTypeKey": "iterations", "displayOrder": 7, "displayable": False}
NO_TARGET = {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target", "displayOrder": 1}
PACE_TARGET = {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "pace.zone", "displayOrder": 6}
RUNNING = {"sportTypeId": 1, "sportTypeKey": "running", "displayOrder": 1}

MAX_STEPS = 50          # Garmin's limit on steps in one workout


class WorkoutError(ValueError):
    pass


def _num(x, lo, hi, what):
    try:
        v = float(x)
    except (TypeError, ValueError):
        raise WorkoutError(f"{what} is not a number")
    if not lo <= v <= hi:
        raise WorkoutError(f"{what} {v:g} is outside {lo:g}–{hi:g}")
    return v


def _step(s, order):
    k = s.get("k", "run")
    if k not in STEP_TYPES:
        raise WorkoutError(f"unknown block type {k!r}")
    by = s.get("by", "time")
    if by not in END:
        raise WorkoutError(f"unknown block length {by!r}")
    out = {
        "type": "ExecutableStepDTO",
        "stepOrder": order,
        "stepType": dict(STEP_TYPES[k]),
        "endCondition": dict(END[by]),
        "targetType": dict(NO_TARGET),
    }
    if by == "time":
        out["endConditionValue"] = round(_num(s.get("v"), 10, 6 * 3600, "duration (s)"))
    elif by == "dist":
        out["endConditionValue"] = round(_num(s.get("v"), 0.05, 50, "distance (km)") * 1000)
    p = s.get("p")
    if p not in (None, "", 0):
        p = _num(p, 150, 600, "pace (s/km)")
        band = _num(s.get("b", 5), 0, 60, "pace band (s/km)")
        # Garmin pace targets are speeds in m/s: the slower pace is the lower value
        out["targetType"] = dict(PACE_TARGET)
        out["targetValueOne"] = round(1000 / (p + band), 4)
        out["targetValueTwo"] = round(1000 / max(p - band, 120), 4)
    note = str(s.get("note") or "").strip()
    if note:
        out["description"] = note[:250]
    return out


def build_workout(name, spec):
    """Turn the planner's step JSON into the body Garmin's workout-service expects."""
    if isinstance(spec, str):
        try:
            spec = json.loads(spec)
        except ValueError as e:
            raise WorkoutError(f"steps are not valid JSON ({e})")
    items = spec.get("steps") if isinstance(spec, dict) else None
    if not items:
        raise WorkoutError("the workout has no steps")

    order = 0
    count = 0
    total = 0.0
    steps = []

    def est(s):
        if s.get("by") == "time":
            return float(s["v"])
        if s.get("by") == "dist" and s.get("p"):
            return float(s["v"]) * float(s["p"])
        return 0.0

    for it in items:
        if "rep" in it:
            n = int(_num(it.get("rep"), 1, 50, "repeats"))
            inner = it.get("steps") or []
            if not inner:
                raise WorkoutError("a repeat has no steps")
            order += 1
            group = {
                "type": "RepeatGroupDTO",
                "stepOrder": order,
                "stepType": dict(REPEAT_TYPE),
                "numberOfIterations": n,
                "endCondition": dict(ITERATIONS),
                "endConditionValue": float(n),
                "smartRepeat": False,
                "workoutSteps": [],
            }
            for s in inner:
                order += 1
                group["workoutSteps"].append(_step(s, order))
                total += n * est(s)
            count += 1 + len(inner)
            steps.append(group)
        else:
            order += 1
            steps.append(_step(it, order))
            total += est(it)
            count += 1
    if count > MAX_STEPS:
        raise WorkoutError(f"{count} steps; Garmin allows {MAX_STEPS}")

    name = (PREFIX + str(name or "Run").strip())[:80]
    return {
        "workoutName": name,
        "sportType": dict(RUNNING),
        "estimatedDurationInSecs": int(total),
        "workoutSegments": [{"segmentOrder": 1, "sportType": dict(RUNNING), "workoutSteps": steps}],
        "description": "Sent from the Hybrid Week Planner",
    }


def _day(text):
    text = str(text or "").strip()[:10]
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise WorkoutError(f"date {text!r} is not YYYY-MM-DD")


def _workout_id(resp):
    if isinstance(resp, dict):
        for k in ("workoutId", "workout_id", "id"):
            if resp.get(k):
                return str(resp[k])
    raise WorkoutError("Garmin did not return a workout id")


def _delete(garmin, wid):
    if not wid:
        return
    try:
        garmin.delete_workout(wid)
    except Exception as e:                       # already deleted in Connect: fine
        if "404" not in str(e) and "not found" not in str(e).lower():
            raise


def sync_workouts(garmin, spreadsheet, now=None):
    """Upload queued planner workouts and write the outcome back to the row."""
    try:
        ws = spreadsheet.worksheet(TAB)
    except Exception:
        print(f"ℹ️  No '{TAB}' tab yet, nothing to send")
        return 0
    rows = ws.get_all_values()
    if not rows:
        return 0
    head = rows[0]
    col = {h: i for i, h in enumerate(head)}
    missing = [h for h in HEADERS if h not in col]
    if missing:
        print(f"❌ '{TAB}' is missing columns: {', '.join(missing)}")
        return 0

    def cell(r, h):
        i = col[h]
        return r[i] if i < len(r) else ""

    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
    done = 0
    for n, r in enumerate(rows[1:], start=2):
        status = cell(r, "Status").strip().lower()
        if status not in ("queued", "delete"):
            continue
        old = cell(r, "Garmin ID").strip()
        name = cell(r, "Name")
        try:
            if status == "delete":
                _delete(garmin, old)
                result = {"Status": "deleted", "Garmin ID": "", "Message": "Removed from Garmin Connect"}
            else:
                day = _day(cell(r, "Date"))
                body = build_workout(name, cell(r, "Steps"))
                _delete(garmin, old)             # a resend replaces the earlier version and its calendar entry
                wid = _workout_id(garmin.upload_workout(body))
                garmin.schedule_workout(wid, day)
                result = {"Status": "sent", "Garmin ID": wid, "Message": f"In your Garmin calendar on {day}"}
            print(f"✅ {name}: {result['Message']}")
        except Exception as e:
            result = {"Status": "error", "Garmin ID": old, "Message": str(e)[:200]}
            print(f"❌ {name}: {e}")
        result["Sent"] = stamp
        for h, v in result.items():
            ws.update_cell(n, col[h] + 1, v)
        done += 1
    if not done:
        print("ℹ️  No workouts waiting to be sent")
    return done
