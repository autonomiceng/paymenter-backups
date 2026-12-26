"""Scheduled wall times, their UTC instants and the settings that identify a schedule."""
import datetime
import hashlib
import json
import time

from .config import configured_timezone, schedule_settings


def due_slots(settings, now=None, since=None, window_seconds=None, kind=None):
    if kind is not None:
        settings = schedule_settings(settings, kind)
    if settings["schedule_frequency"] == "off":
        return
    now = time.time() if now is None else now
    zone = configured_timezone(settings.get("schedule_timezone"))
    # Enumerating real UTC minutes handles local gaps naturally; repeated wall
    # slots share a single durable identifier and therefore execute once.
    window = min(settings["request_max_age"], 172800) if window_seconds is None else min(window_seconds, 8 * 86400)
    lower = now - window
    if since is not None:
        lower = max(lower, since)
    start = int(lower // 60)
    end = int(now // 60)
    seen = set()
    for minute in range(start, end + 1):
        if minute * 60 < lower:
            continue
        if since is not None and minute * 60 <= since:
            continue
        slot = slot_at(settings, minute, zone)
        if slot is not None and slot not in seen:
            seen.add(slot)
            yield slot, minute * 60


def next_slot(settings, now=None, horizon=8 * 86400, kind=None):
    """First future schedule minute, using the same rules as due_slots."""
    if kind is not None:
        settings = schedule_settings(settings, kind)
    if settings["schedule_frequency"] == "off":
        return None
    now = time.time() if now is None else now
    zone = configured_timezone(settings.get("schedule_timezone"))
    start = int(now // 60) + 1
    seen = {slot for slot, _ in due_slots(settings, now, window_seconds=86400)}
    for minute in range(start, start + horizon // 60):
        slot = slot_at(settings, minute, zone)
        if slot is not None and slot not in seen:
            return minute * 60
    return None


def slot_at(settings, minute, zone):
    """The schedule slot a UTC minute starts, or None. A repeated local time runs at its first pass only."""
    local = datetime.datetime.fromtimestamp(minute * 60, zone)
    if local.fold:
        return None
    if settings["schedule_frequency"] == "hourly":
        matches = local.hour % settings["database_every_hours"] == 0 and local.minute == settings["database_minute"]
    else:
        matches = local.strftime("%H:%M") == settings["schedule_time"]
    if not matches or (settings["schedule_frequency"] == "weekly" and local.weekday() not in settings["schedule_weekdays"]):
        return None
    return local.strftime("%Y-%m-%dT%H:%M") + "@" + settings["schedule_timezone"]


def schedule_fingerprint(settings):
    fields = ("enabled", "schedule_frequency", "schedule_time", "schedule_timezone", "schedule_weekdays")
    values = {key: settings[key] for key in fields}
    values["schedule_weekdays"] = sorted(set(values["schedule_weekdays"]))
    if settings["schedule_frequency"] == "hourly":
        values.update(database_every_hours=settings["database_every_hours"], database_minute=settings["database_minute"])
    return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
