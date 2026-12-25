import contextlib
import ipaddress
import re
import urllib.parse
import fcntl
import os
import stat
import time

from .common import BackupError, atomic_json, identity, read_json
from .config import billing_fingerprint
from .process import app_workers, ask_bounded_workers_to_finish, group_members


DATABASE_LOCK_WAIT = 60
# Paymenter's cron job records the billing times every minute.
BILLING_GUARD_MAX_AGE = 180


def job_lock_wait(settings):
    return max(settings["lock_timeout"], DATABASE_LOCK_WAIT) if settings.get("mode") == "database-online" else settings["lock_timeout"]


def billing_hold(settings):
    """Seconds a backup admitted now may keep Paymenter's jobs waiting."""
    return job_lock_wait(settings) + settings["capture_timeout"] + 30


def billing_window(settings):
    """Seconds before and after a billing instant in which no backup may start."""
    margin = settings["billing_margin_seconds"]
    return billing_hold(settings) + margin, 60 + margin


def overlaps_billing(start, settings, instants):
    before, after = billing_window(settings)
    return any(billing - before <= start <= billing + after for billing in instants)


TEMPLATE_LIMIT = 65536

MARKERS = ("storage/framework/down", "storage/framework/maintenance.php")


def strict_payload(app):
    try:
        value = read_json(app / MARKERS[0])
        identity(app / MARKERS[1])
    except (OSError, BackupError):
        raise BackupError("maintenance-unsafe") from None
    try:
        template_size = len(value.get("template", "").encode("utf-8"))
    except (AttributeError, UnicodeError):
        raise BackupError("maintenance-unsafe") from None
    if value.get("status") != 503 or value.get("except") or value.get("secret") or value.get("redirect") or not isinstance(value.get("template"), str) or not value["template"] or template_size > TEMPLATE_LIMIT:
        raise BackupError("maintenance-unsafe")
    return value


def web_origin(url):
    """Canonical http(s) origin, or None when the address isn't one."""
    try:
        if not isinstance(url, str) or not url or any(ord(char) <= 32 or ord(char) == 127 for char in url) or "\\" in url:
            raise ValueError()
        url.encode("utf-8")
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None or parsed.password is not None or "?" in url or "#" in url or not re.fullmatch(r"(?:\[[0-9a-fA-F:.]+\]|[a-zA-Z0-9.-]+)(?::[0-9]{1,5})?", parsed.netloc):
            raise ValueError()
        host = parsed.hostname.lower()
        if ":" in host:
            address = ipaddress.IPv6Address(host)
            if address.ipv4_mapped is not None:
                raise ValueError()
            host = "[" + str(address) + "]"
        elif len(host) > 253 or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label, re.ASCII) for label in host.split(".")):
            raise ValueError()
        port = parsed.port
        if port is not None and not 1 <= port <= 65535:
            raise ValueError()
        default_port = 443 if parsed.scheme == "https" else 80
        return parsed.scheme + "://" + host + (":" + str(port) if port not in (None, default_port) else "")
    except (ValueError, TypeError, UnicodeError):
        return None


def billing_admission(state, envelope, now=None):
    now = time.time() if now is None else now
    settings = envelope["settings"]
    try:
        guard = read_json(state.root / "billing-guard.json")
        if not envelope.get("billing", {}).get("daily_time") or guard["fingerprint"] != billing_fingerprint(envelope["billing"]):
            raise ValueError()
        age = now - guard["generated_at"]
        if not 0 <= age <= BILLING_GUARD_MAX_AGE or not guard["instants"] or max(guard["instants"]) < now + 86400:
            raise ValueError()
        protected = [float(item) for item in guard["instants"]]
    except (KeyError, TypeError, ValueError, BackupError):
        raise BackupError("billing-guard-stale") from None
    if overlaps_billing(now, settings, protected):
        raise BackupError("billing-window-protected")
    return {"admitted_at": now, "hold_deadline": now + billing_hold(settings),
            "protected_instants": protected, "effective_timezone": guard.get("timezone"),
            "expression": guard.get("expression")}


def coordination_paths(state, envelope, inventory=None):
    """Verify launcher configuration before taking any of its locks."""
    from .discovery import admission, discover
    errors, paths = admission(envelope, inventory if inventory is not None else discover(state, envelope))
    if errors:
        first = errors[0]
        raise BackupError(first["code"], first["field"], first["detail"])
    if not paths:
        raise BackupError("job-locks-unverified")
    for path in paths:
        info = os.stat(path, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise BackupError("job-locks-unverified")
    return paths


def database_coordination_paths(state, envelope, inventory=None):
    """Coordinate finite jobs; continuous writers may overlap an online snapshot."""
    from .discovery import admission, discover
    inventory = inventory if inventory is not None else discover(state, envelope)
    if inventory["state"] != "ok":
        raise BackupError(inventory["error"] or "job-discovery-incomplete")
    if not envelope["settings"]["job_lock_paths"] and all(
            item["coordination"] in ("uncoordinated", "continuous") and item["lock"] is None
            for item in inventory["items"]):
        return []
    errors, paths = admission(envelope, inventory, database_only=True)
    if errors:
        first = errors[0]
        raise BackupError(first["code"], first["field"], first["detail"])
    return paths


@contextlib.contextmanager
def coordination(state, envelope, *, required=True):
    descriptors = []
    asked = set()
    entered = False
    try:
        paths = coordination_paths(state, envelope) if required else database_coordination_paths(state, envelope)
        if not paths:
            # Fresh discovery proved no finite coordination to acquire.
            atomic_json(state.root / "job-coordination.json", {"state": "absent", "checked_at": time.time()})
            entered = True
            yield False
            return
        if not required:
            # Freshly verified setup replaces absence even if billing or jobs defer us.
            atomic_json(state.root / "job-coordination.json", {"state": "verified", "checked_at": time.time()})
            # A partial acquisition can already pause the scheduler.
            billing_admission(state, envelope)
        deadline = time.monotonic() + (job_lock_wait(envelope["settings"]) if not required else envelope["settings"]["lock_timeout"])
        for path in sorted(set(paths)):
            descriptor = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
            descriptors.append(descriptor)
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1:
                raise BackupError("job-locks-unverified")
            while True:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise BackupError("job-lock-busy")
                    if required:
                        ask_bounded_workers_to_finish(state.app, asked)
                    time.sleep(0.05)
        for path, descriptor in zip(sorted(set(paths)), descriptors):
            current = os.stat(path, follow_symlinks=False)
            held = os.fstat(descriptor)
            if (current.st_dev, current.st_ino) != (held.st_dev, held.st_ino):
                raise BackupError("job-lock-unsafe")
        if app_workers(state.app, held_locks=descriptors, allow_continuous=not required):
            raise BackupError("job-workers-running")
        entered = True
        yield True
    except (BackupError, OSError) as error:
        if not required and not entered and (isinstance(error, OSError) or error.code not in (
                "job-lock-busy", "billing-guard-stale", "billing-window-protected")):
            cause = error.code if isinstance(error, BackupError) else "job-locks-unverified"
            atomic_json(state.root / "job-coordination.json", {"state": "unverified", "checked_at": time.time(), "error": cause})
            raise BackupError("job-coordination-unverified") from None
        if isinstance(error, OSError) and not entered:
            raise BackupError("job-locks-unverified") from None
        raise
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def cleanup(state, journal):
    """Shared release/recovery path. Down always comes before bootstrap stub."""
    if any(group_members(group) for group in journal.get("groups", [])):
        raise BackupError("process-state-uncertain")
    owned = journal.get("owned_markers", {})
    # Validate *all* extant markers before removing any: replacements stay closed.
    for relative in MARKERS:
        path = state.app / relative
        if relative in owned and path.exists():
            try:
                if identity(path) != owned[relative]:
                    raise BackupError("maintenance-ownership-uncertain")
            except OSError:
                raise BackupError("maintenance-ownership-uncertain") from None
        elif relative not in owned and relative in journal.get("initial_markers", {}):
            if not path.exists() or identity(path) != journal["initial_markers"][relative]:
                raise BackupError("maintenance-ownership-uncertain")
        elif relative not in owned and path.exists():
            raise BackupError("maintenance-ownership-uncertain")
    for relative in MARKERS:
        if relative in owned:
            path = state.app / relative
            if path.exists():
                if identity(path) != owned[relative]:
                    raise BackupError("maintenance-ownership-uncertain")
                path.unlink()
                directory = os.open(path.parent, os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
    journal["service_recovered"] = True
    journal["hold_ended_at"] = time.time()
    state.save(journal)


def recover(state, execute=False, auto=False, run_id=None, acknowledge=False):
    results = []
    if not state.initialized:
        return results
    with state.lock(create=execute or auto or acknowledge):
        # A named run needs only its own record: its cleanup proves every marker it removes.
        for journal in state.journals(run_id):
            if journal.get("service_recovered") or journal.get("recovery_acknowledged"):
                continue
            item = {"run_id": journal["run_id"], "phase": journal["phase"], "action": "inspect"}
            if acknowledge:
                if not run_id:
                    raise BackupError("run-id-required")
                journal["recovery_acknowledged"] = {"at": time.time(), "owner_uid": os.getuid()}
                state.save(journal)
                item["action"] = "acknowledged"
            elif execute or auto:
                try:
                    cleanup(state, journal)
                    item["action"] = "recovered"
                except BackupError as error:
                    journal["recovery_error"] = error.code
                    state.save(journal)
                    item["error"] = error.code
            results.append(item)
    if run_id and not any(item["run_id"] == run_id for item in results) and acknowledge:
        raise BackupError("unresolved-run-not-found")
    return results


def schedule_admission(state, envelope):
    """Validate future backup slots against observed native billing instants."""
    from .requests import due_slots
    from .config import schedule_settings
    settings = dict(schedule_settings(envelope["settings"], "full"), mode="full-quiesced")
    if not settings["enabled"]:
        return
    envelope = dict(envelope, settings=settings)
    now = time.time()
    try:
        billing_admission(state, envelope, now)
    except BackupError as error:
        if error.code != "billing-window-protected":
            raise
    guard = read_json(state.root / "billing-guard.json")
    horizon = min(max(guard["instants"]), now + 8 * 86400)
    # due_slots enumerates at most two days; use consecutive windows, preserving
    # the source event's UTC billing instants rather than synthesizing billing.
    cursor = now
    seen = set()
    while cursor < horizon:
        cursor = min(cursor + 86400, horizon)
        window = dict(settings, request_max_age=86400)
        for slot, instant in due_slots(window, cursor):
            if instant < now or slot in seen:
                continue
            seen.add(slot)
            if overlaps_billing(instant, settings, guard["instants"]):
                raise BackupError("schedule-overlaps-billing")
