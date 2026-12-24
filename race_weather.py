"""Race-day forecast for the planner: writes the "Race weather" tab.

Races are read from the Schedule tab (cells with "race" or "half marathon" and a place in brackets).
From 15 days before a race, the hourly forecast between 9:00 and 17:00 comes from Open-Meteo (free, no key).
Only the town's coordinates are sent. One row per race: Date, Race, Place, Updated, Hourly (JSON).
"""

import json
import re
from datetime import date, datetime, timedelta

import gspread
import requests

TAB = "Race weather"
HEADER = ["Date", "Race", "Place", "Updated", "Hourly"]
DAYS_AHEAD = 15          # Open-Meteo forecasts up to 16 days, today included
HOURS = range(9, 18)
PLACES = [               # (pattern in the race's name, town, latitude, longitude)
    (r"den haag|cpc|the hague", "The Hague", 52.08, 4.31),
    (r"delft", "Delft", 52.01, 4.36),
    (r"groningen|stadspark", "Groningen", 53.21, 6.55),
]


def week_start(text, today):
    """Monday of a "Dec 28 - Jan 03" cell: the year that puts it closest to today."""
    m = re.match(r"\s*([A-Za-z]{3})\w*\s+(\d{1,2})", str(text or ""))
    if not m:
        return None
    options = []
    for year in (today.year - 1, today.year, today.year + 1):
        try:
            options.append(datetime.strptime(f"{m.group(1)} {m.group(2)} {year}", "%b %d %Y").date())
        except ValueError:
            pass
    return min(options, key=lambda d: abs((d - today).days)) if options else None


def upcoming_races(rows, today):
    """[(date, name, place)] for races with a known place in the next DAYS_AHEAD days."""
    if not rows:
        return []
    header = [str(h).strip().lower() for h in rows[0]]
    days = [next((i for i, h in enumerate(header) if h.startswith(d)), None)
            for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")]
    if "dates" not in header or None in days:
        return []
    out = []
    for row in rows[1:]:
        monday = week_start(row[header.index("dates")] if len(row) > header.index("dates") else "", today)
        if not monday:
            continue
        for offset, col in enumerate(days):
            name = str(row[col]).strip() if col < len(row) else ""
            day = monday + timedelta(days=offset)
            if not re.search(r"\brace\b(?! pace)|half marathon", name, re.I) or not 0 <= (day - today).days <= DAYS_AHEAD:
                continue
            place = next((p for p in PLACES if re.search(p[0], name, re.I)), None)
            if place:
                out.append((day, name, place))
    return out


def forecast(day, lat, lon):
    r = requests.get("https://api.open-meteo.com/v1/forecast", timeout=30, params={
        "latitude": lat, "longitude": lon, "timezone": "Europe/Amsterdam",
        "start_date": day.isoformat(), "end_date": day.isoformat(),
        "hourly": "temperature_2m,precipitation,wind_speed_10m,wind_gusts_10m,wind_direction_10m"})
    r.raise_for_status()
    h = r.json()["hourly"]
    out = []
    for i, stamp in enumerate(h["time"]):
        hour = int(stamp[11:13])
        values = [h[k][i] for k in ("temperature_2m", "wind_speed_10m", "wind_gusts_10m", "wind_direction_10m", "precipitation")]
        if hour in HOURS and None not in values[:2] and values[3] is not None:
            out.append(dict(zip(("h", "t", "w", "g", "d", "r"), [hour] + values)))
    return out


def sync_race_weather(spreadsheet, today=None):
    today = today or date.today()
    races = upcoming_races(spreadsheet.worksheet("Schedule").get_all_values(), today)
    if not races:
        return
    try:
        sheet = spreadsheet.worksheet(TAB)
    except gspread.WorksheetNotFound:
        sheet = spreadsheet.add_worksheet(title=TAB, rows=20, cols=len(HEADER))
        sheet.update(range_name="A1", values=[HEADER])
    dates = sheet.col_values(1)
    for day, name, (_, town, lat, lon) in races:
        hourly = forecast(day, lat, lon)
        if not hourly:
            print(f"  No forecast yet for {name}")
            continue
        key = day.isoformat()
        n = dates.index(key) + 1 if key in dates else len(dates) + 1
        if key not in dates:
            dates.append(key)
        # RAW keeps the date as text, so the sheet's locale can't change it
        sheet.update(range_name=f"A{n}:E{n}", value_input_option="RAW",
                     values=[[key, name, town, today.isoformat(), json.dumps(hourly, separators=(",", ":"))]])
        print(f"  Race weather: {name}, {day.isoformat()}")
