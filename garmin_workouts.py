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

For every queued row the script uploads the workout as "Planner · <Name>" and schedules it on Date. A run
sent before is updated in place, so a day it was moved to in Garmin Connect stays (see _send). The Garmin Connect app then shows it in the
calendar, from where it goes to the watch. Rows in any other status are left alone.
"""

import json
from datetime import date, datetime

TAB = "Garmin Workouts"
HEADERS = ["Key", "Date", "Name", "Steps", "Status", "Requested", "Garmin ID", "Sent", "Message"]   # + "Scheduled", added by this script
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


def _schedules(garmin, wid, around):
    """Calendar entries of one workout in the months around a date: [(schedule id, date), ...]."""
    out = []
    d = date.fromisoformat(around)
    months = {(d.year, d.month)}
    for delta in (-20, 20):
        x = date.fromordinal(d.toordinal() + delta)
        months.add((x.year, x.month))
    for y, m in sorted(months):
        try:
            cal = garmin.get_scheduled_workouts(y, m) or {}
        except Exception:
            continue
        for it in cal.get("calendarItems") or []:
            if it.get("itemType") == "workout" and str(it.get("workoutId") or "") == str(wid) and it.get("id"):
                out.append((str(it["id"]), str(it.get("date") or "")[:10]))
    return out


def _send(garmin, name, steps, day, old, scheduled):
    """Upload or update one workout. Returns (workout id, message).

    A workout sent before is updated in place: it keeps its id and its calendar entry, so a day you moved it
    to in Garmin Connect stays. Only when the planner itself moved the run (Date differs from the date this
    script scheduled it on) is the calendar entry moved to the planner's day.
    """
    body = build_workout(name, steps)
    if old:
        try:
            garmin.update_workout(old, body)
        except Exception as e:
            if "404" not in str(e) and "not found" not in str(e).lower():
                raise
            old = ""                              # deleted in Connect: upload it again below
    if not old:
        wid = _workout_id(garmin.upload_workout(body))
        garmin.schedule_workout(wid, day)
        return wid, f"In your Garmin calendar on {day}"
    entries = _schedules(garmin, old, day)
    if not entries:
        garmin.schedule_workout(old, day)
        return old, f"Updated, and in your Garmin calendar on {day}"
    if scheduled and scheduled != day:            # the planner moved this run
        sid, _ = entries[0]
        garmin.reschedule_workout(sid, day)
        return old, f"Updated and moved to {day} in your Garmin calendar"
    days = sorted({d for _, d in entries})
    return old, "Updated; still in your Garmin calendar on " + ", ".join(days)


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
    head = list(rows[0])
    missing = [h for h in HEADERS if h not in head]
    if missing:
        print(f"❌ '{TAB}' is missing columns: {', '.join(missing)}")
        return 0
    if "Scheduled" not in head:                   # the day this script put the workout on (added Dec 2026)
        if ws.col_count < len(head) + 1:
            ws.add_cols(len(head) + 1 - ws.col_count)
        ws.update_cell(1, len(head) + 1, "Scheduled")
        head = head + ["Scheduled"]
    col = {h: i for i, h in enumerate(head)}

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
                result = {"Status": "deleted", "Garmin ID": "", "Scheduled": "", "Message": "Removed from Garmin Connect"}
            else:
                day = _day(cell(r, "Date"))
                wid, msg = _send(garmin, name, cell(r, "Steps"), day, old, cell(r, "Scheduled").strip()[:10])
                result = {"Status": "sent", "Garmin ID": wid, "Scheduled": day, "Message": msg}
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


def _find_id(obj):
    """The first workoutId anywhere in a Garmin response."""
    if isinstance(obj, dict):
        if obj.get("workoutId"):
            return str(obj["workoutId"])
        obj = list(obj.values())
    if isinstance(obj, list):
        for v in obj:
            if isinstance(v, (dict, list)):
                f = _find_id(v)
                if f:
                    return f
    return ""


def link_runs(garmin, spreadsheet, run_sheet="Garmin Data", days=45):
    """Fill "Workout ID" on recent runs that followed a planner workout, so the planner can report on them.

    Garmin names such a run after the workout ("... Planner · 7 × 400 m"). The id comes from the activity
    itself when Garmin gives it; otherwise the workout is matched by name to the planner row whose day is
    closest to the run (a workout moved to another day in Garmin Connect still matches).
    """
    try:
        data = spreadsheet.worksheet(run_sheet)
        tab = spreadsheet.worksheet(TAB)
    except Exception:
        return 0
    rows = data.get_all_values()
    if not rows:
        return 0
    head = list(rows[0])
    if "Workout ID" not in head:
        if data.col_count < len(head) + 1:
            data.add_cols(len(head) + 1 - data.col_count)
        data.update_cell(1, len(head) + 1, "Workout ID")
        head = head + ["Workout ID"]
    col = {h: i for i, h in enumerate(head)}
    need = ("Date", "Activity Name", "Activity ID")
    if any(h not in col for h in need):
        return 0

    def cell(r, h):
        i = col[h]
        return r[i] if i < len(r) else ""

    sent = []
    t = tab.get_all_values()
    if t:
        tc = {h: i for i, h in enumerate(t[0])}
        for r in t[1:]:
            g = lambda h: r[tc[h]] if h in tc and tc[h] < len(r) else ""
            if g("Garmin ID"):
                sent.append({"name": PREFIX + g("Name").strip(), "id": g("Garmin ID").strip(),
                             "day": (g("Scheduled") or g("Date")).strip()[:10]})
    cutoff = date.fromordinal(date.today().toordinal() - days).isoformat()
    linked = 0
    for n, r in enumerate(rows[1:], start=2):
        name, aid, day = cell(r, "Activity Name"), cell(r, "Activity ID"), cell(r, "Date")[:10]
        if cell(r, "Workout ID") not in ("", "-") or not aid or day < cutoff or PREFIX.strip() not in name:
            continue
        wid = ""
        try:
            try:
                linked_w = garmin.get_activity_workouts(aid) or []
            except Exception as e:                # still try to match by name below
                print(f"  workout link {aid}: {e}")
                linked_w = []
            wid = _find_id(linked_w)
            if not wid:
                wname = next(((w.get("workoutName") or "").strip() for w in linked_w if isinstance(w, dict)), "")
                cands = [s for s in sent if s["name"] == (wname or name[name.index(PREFIX.strip()):].strip())]
                if cands:
                    def gap(s):
                        try:
                            return abs(date.fromisoformat(s["day"]).toordinal() - date.fromisoformat(day).toordinal())
                        except ValueError:
                            return 99
                    best = min(cands, key=gap)
                    if gap(best) <= 10:
                        wid = best["id"]
        except Exception as e:
            print(f"  workout link {aid}: {e}")
        if (wid or "-") != cell(r, "Workout ID"):
            data.update_cell(n, col["Workout ID"] + 1, wid or "-")
        linked += 1 if wid else 0
    if linked:
        print(f"✅ Linked {linked} run(s) to the planner workout they followed")
    return linked
