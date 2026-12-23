"""Durable requests and DST-aware backup schedule slots."""
import datetime
import contextlib
import hashlib
import json
import math
import pathlib
import time
import uuid

from .common import BackupError, TRANSIENT_ERRORS, atomic_json, private_file, read_json
from .process import detach, process_identity
from .config import configured_timezone, schedule_settings

ACTIONS = ("run", "verify", "deliver", "retrieve", "retention", "destination-test", "delete")
ACTIVE = ("pending", "deferred", "launching", "running")
MODES = ("full-quiesced", "database-online")
CAPTURE_RETRY_ERRORS = frozenset({"child-failed", "child-timeout", "capture-timeout",
                                 "capture-interrupted", "capture-failed", "dump-empty", "extension-files-changed"})
CAPTURE_ATTEMPTS = 3


def captured_run(state, item):
    """The journal closes the crash gap between capture and request publication."""
    return next((run for run in state.journals() if run.get("request_id") == item["request_id"]
                 and run.get("capture_complete") and run.get("service_recovered")), None)


def resume_delivery(item, journal):
    item["result"] = {"run_id": journal["run_id"], "local_complete": journal.get("local_complete", False)}
    item.update(action="deliver", arguments={"run_id": journal["run_id"]}, delivery_attempts=0)
    if journal.get("delivery_scope"):
        item["delivery_scope"] = journal["delivery_scope"]


def path(state, request_id, history=True):
    # Reuse the strict run-ID grammar without creating a run.
    state.run_path(request_id)
    target = state.root / "requests" / (request_id + ".json")
    if target.is_symlink():
        raise BackupError("private-state-permissions")
    if history and not target.exists():
        from .history import recent_path
        return recent_path(state, 'requests', request_id) or target
    return target


def read_request(state, request_id):
    target = path(state, request_id, history=False)
    if not target.exists():
        from .history import recent_record
        item = recent_record(state, 'requests', request_id)
        if item is not None:
            return item
    return read_json(target)


def create(state, action="run", arguments=None, slot=None, scheduled_metadata=None):
    if action not in ACTIONS:
        raise BackupError("request-action-invalid")
    arguments = arguments or {}
    if scheduled_metadata is not None and (not slot or set(scheduled_metadata) not in ({"slot_at", "schedule_fingerprint", "schedule_since"}, {"slot_at", "schedule_fingerprint", "schedule_since", "schedule_kind"})):
        raise BackupError("request-arguments-invalid")
    if set(arguments) - {"run_id", "execute", "mode", "actor", "location"}:
        raise BackupError("request-arguments-invalid")
    if "mode" in arguments and (action != "run" or arguments["mode"] not in MODES):
        raise BackupError("request-arguments-invalid")
    if "actor" in arguments and (type(arguments["actor"]) is not int or arguments["actor"] < 0):
        raise BackupError("request-arguments-invalid")
    if "location" in arguments and (action != "delete" or arguments["location"] not in ("local", "s3", "all")):
        raise BackupError("request-arguments-invalid")
    if action in ("verify", "deliver", "retrieve", "delete"):
        state.run_path(arguments.get("run_id"))
    if action == "delete" and arguments.get("execute") is not True:
        raise BackupError("delete-confirmation-required")
    request_id = hashlib.sha256((state.uuid + ":" + slot).encode()).hexdigest()[:32] if slot else uuid.uuid4().hex
    target = state.root / 'requests' / (request_id + '.json')
    with state.lock("requests.lock"):
        if target.is_symlink():
            raise BackupError('private-state-permissions')
        if target.exists():
            return read_json(target)
        from .history import replay
        previous = replay(state, request_id)
        if previous is not None:
            return previous
        existing = list_requests(state, history=False)
        if not slot:
            # A repeated click returns the waiting request instead of queueing a copy.
            comparable = {key: value for key, value in arguments.items() if key != "actor"}
            for item in existing:
                if (item.get("status") in ("pending", "deferred") and not item.get("slot") and item.get("action") == action
                        and {key: value for key, value in item.get("arguments", {}).items() if key != "actor"} == comparable):
                    return item
        if action == "delete":
            from . import artifacts
            journal = artifacts.journal(state, arguments["run_id"])
            if journal.get("retained_deleted"):
                raise BackupError("artifact-deleted")
            if not journal.get("local_complete") and not journal.get("remote_delivered") and not journal.get("delete_intent"):
                raise BackupError("run-incomplete")
            if any(item.get("status") in ACTIVE and item.get("arguments", {}).get("run_id") == arguments["run_id"] for item in existing):
                raise BackupError("delete-conflict")
        item = {"schema_version": 1, "request_id": request_id, "installation_uuid": state.uuid,
                "created_at": time.time(), "action": action, "arguments": arguments,
                "slot": slot, "status": "pending", "attempts": 0}
        if scheduled_metadata is not None:
            item.update(scheduled_metadata)
        atomic_json(target, item)
    return item


def list_requests(state, history=True, unreadable=None):
    from .history import active_records
    items = active_records(state, 'requests', unreadable=unreadable)
    if history:
        from .history import recent_index, read_entry
        items += [read_entry(state, 'requests', entry) for entry in recent_index(state, 'requests')]
    return items


def iter_evidence(state, *, actions, statuses, terminal_after=None, unreadable=None):
    """Read work first, then one matching terminal payload at a time: active work, then the last finished first.

    Receipt metadata selects evidence without decoding unrelated history.
    Damaged terminal entries are local to that evidence; work still fails closed.
    """
    from .history import read_entry, recent_index, replay

    def matches(item):
        return item.get('action') in actions and item.get('status') in statuses

    work = list_requests(state, history=False, unreadable=unreadable)
    seen = {None, *(item['request_id'] for item in work)}
    rows = [item for item in work if matches(item)] + [entry for entry in recent_index(state, 'requests') if entry['id'] not in seen]
    for entry in sorted(rows, reverse=True, key=lambda row: (row.get('status') in ACTIVE,
                        row.get('terminal_at') or row.get('finished_at') or row['created_at'])):
        if 'request_id' in entry:
            yield entry
            continue
        if terminal_after is not None and entry['terminal_at'] is not None and entry['terminal_at'] < terminal_after:
            continue  # Callers that pass terminal_after only need history finished after it.
        try:
            receipt = replay(state, entry['id'])
            if receipt is None or not matches(receipt):
                continue
            item = read_entry(state, 'requests', entry)
        except (BackupError, OSError):
            continue
        if matches(item):
            yield item


def cancel(state, request_id):
    # Match the run -> requests lock order used by coverage reconciliation.
    needs_run_lock = read_request(state, request_id)["action"] == "deliver"
    with contextlib.ExitStack() as locks:
        if needs_run_lock:
            locks.enter_context(state.lock())
        locks.enter_context(state.lock("requests.lock"))
        item = read_request(state, request_id)
        if item["action"] == "deliver" and not needs_run_lock:
            # A worker/tick converted the request. Release requests.lock before
            # taking the journal lock, then re-read status and action below.
            locks.close()
            locks.enter_context(state.lock())
            locks.enter_context(state.lock("requests.lock"))
            item = read_request(state, request_id)
        if item["status"] not in ("pending", "deferred"):
            raise BackupError("request-not-cancellable")
        item["status"] = "cancelled"
        item["updated_at"] = time.time()
        atomic_json(path(state, request_id), item)
        if item["action"] == "deliver":
            from . import artifacts
            try:
                journal = artifacts.journal(state, item["arguments"]["run_id"])
            except BackupError as error:
                if error.code != "run-not-found":
                    raise
            else:
                journal["delivery_required"] = False
                state.save(journal)
    return {"request_id": request_id, "status": "cancelled"}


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
        local = datetime.datetime.fromtimestamp(minute * 60, zone)
        if settings.get("settings_version", 1) == 2 and local.fold:
            continue
        if not slot_matches(settings, local):
            continue
        if settings["schedule_frequency"] == "weekly" and local.weekday() not in settings["schedule_weekdays"]:
            continue
        slot = local.strftime("%Y-%m-%dT%H:%M") + "@" + settings["schedule_timezone"]
        if slot not in seen:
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
    seen = {slot for slot, _ in due_slots(settings, now, window_seconds=86400)} if settings.get("settings_version", 1) == 2 else set()
    for minute in range(start, start + horizon // 60):
        local = datetime.datetime.fromtimestamp(minute * 60, zone)
        if settings.get("settings_version", 1) == 2 and local.fold:
            continue
        if not slot_matches(settings, local):
            continue
        if settings["schedule_frequency"] == "weekly" and local.weekday() not in settings["schedule_weekdays"]:
            continue
        slot = local.strftime("%Y-%m-%dT%H:%M") + "@" + settings["schedule_timezone"]
        if slot not in seen:
            return minute * 60
    return None


def slot_matches(settings, local):
    if settings["schedule_frequency"] == "hourly":
        return local.hour % settings["database_every_hours"] == 0 and local.minute == settings["database_minute"]
    return local.strftime("%H:%M") == settings["schedule_time"]


def schedule_fingerprint(settings):
    fields = ("enabled", "schedule_frequency", "schedule_time", "schedule_timezone", "schedule_weekdays")
    values = {key: settings[key] for key in fields}
    values["schedule_weekdays"] = sorted(set(values["schedule_weekdays"]))
    if settings["schedule_frequency"] == "hourly":
        values.update(database_every_hours=settings["database_every_hours"], database_minute=settings["database_minute"])
    return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _sync_schedule(state, settings, now):
    if settings.get("settings_version", 1) == 2:
        return _sync_schedules_v2(state, settings, now)
    target = state.root / "schedule.json"
    fingerprint = schedule_fingerprint(settings)
    previous = None
    if target.exists() or target.is_symlink():
        private_file(target)
        previous = read_json(target)
        if (not isinstance(previous, dict) or previous.get("schema_version") != 1
                or not isinstance(previous.get("fingerprint"), str)
                or type(previous.get("since")) not in (int, float)
                or not math.isfinite(previous["since"])):
            raise BackupError("private-state-permissions")
    if previous is None or previous["fingerprint"] != fingerprint or previous["since"] > now:
        previous = {"schema_version": 1, "fingerprint": fingerprint, "since": now}
        atomic_json(target, previous)
    return previous


def sync_schedule(state, settings, now=None, settings_loader=None):
    """Record schedule edits at save time without starting work or backfilling."""
    with state.lock("config.lock", timeout=10), state.lock("tick.lock", timeout=10):
        if settings_loader is not None:
            settings = settings_loader()
        return _sync_schedule(state, settings, time.time() if now is None else now)


def tick(state, envelope, command_prefix, envelope_loader=None, database_context=None, framework_context=None):
    from .maintenance import recover
    # Independently usable recovery is called by the CLI before bridge reads too.
    if (state.app / "storage/framework/down").exists():
        return {"maintenance": True, "recovery": recover(state, auto=True)}
    settings = envelope["settings"]
    if not settings.get("extension_enabled", True):
        return {"enabled": False}
    with state.lock("config.lock", timeout=10), state.lock("tick.lock"):
        if envelope_loader is not None:
            envelope = envelope_loader()
            settings = envelope["settings"]
            if not settings.get("extension_enabled", True):
                return {"enabled": False}
        now = time.time()
        from .history import maintain
        maintain(state, now)
        from .discovery import refresh_cache
        refresh_cache(state, envelope, now)
        epoch = _sync_schedule(state, settings, now)
        v2 = settings.get("settings_version", 1) == 2
        kinds = ("full", "database") if v2 else (None,)
        dues = {}
        for kind in kinds:
            view = schedule_settings(settings, kind) if v2 else settings
            current = epoch["kinds"][kind] if v2 else epoch
            due = []
            if view["enabled"]:
                lower = max(current["since"], now - 8 * 86400)
                due = list(due_slots(view, now, since=lower, window_seconds=8 * 86400))
                if due:
                    slot, instant = due[-1]
                    slot += ":" + current["fingerprint"][:16] + ":" + str(current["since"])
                    metadata = {"slot_at": instant, "schedule_fingerprint": current["fingerprint"], "schedule_since": current["since"]}
                    if v2:
                        slot = kind + ":" + slot
                        metadata["schedule_kind"] = kind
                    mode = ("full-quiesced" if kind == "full" else "database-online") if v2 else settings["mode"]
                    create(state, arguments={"mode": mode}, slot=slot, scheduled_metadata=metadata)
            dues[kind] = due
        reconcile_coverage(state, envelope, cheap_only=True)
        with state.lock("requests.lock"):
            items = list_requests(state, history=False)
            eligible = []
            for item in items:
                if item["status"] in ("launching", "running"):
                    if item.get("worker") and process_identity(item["worker"]["pid"]) == item["worker"]:
                        return {"busy": True}
                    item["status"] = "deferred"
                    item["error"] = "worker-interrupted"
                if item["status"] not in ("pending", "deferred"):
                    continue
                if item["action"] == "run":
                    journal = captured_run(state, item)
                    if journal is not None:
                        if journal.get("delivery_required", settings["destination"] == "s3"):
                            resume_delivery(item, journal)
                        else:
                            item.update(status="complete", result={"run_id": journal["run_id"], "local_complete": journal.get("local_complete", False)})
                            item.setdefault("finished_at", now)
                            atomic_json(path(state, item["request_id"]), item)
                            continue
                    elif item.get("capture_attempts", 0) >= CAPTURE_ATTEMPTS:
                        item.update(status="failed", error="worker-interrupted")
                        atomic_json(path(state, item["request_id"]), item)
                        continue
                kind = item.get("schedule_kind") if v2 else None
                current = epoch["kinds"].get(kind) if v2 else epoch
                view = schedule_settings(settings, kind) if v2 and kind in kinds else settings
                due = dues.get(kind, [])
                if item["action"] == "run" and item.get("slot") and (current is None or not view["enabled"]
                        or item.get("schedule_fingerprint") != current["fingerprint"]
                        or item.get("schedule_since") != current["since"]
                        or (due and item.get("slot_at", 0) < due[-1][1])):
                    item.update(status="cancelled", error="schedule-superseded", updated_at=now)
                    atomic_json(path(state, item["request_id"]), item)
                    continue
                waiting_for_jobs = (item["action"] == "run" and item["arguments"].get("mode") == "database-online"
                                    and "job_wait_since" in item)
                if item["action"] != "deliver" and now - item["created_at"] > settings["request_max_age"] and not waiting_for_jobs:
                    item["status"] = "expired"
                    item.setdefault("finished_at", now)
                    atomic_json(path(state, item["request_id"]), item)
                    continue
                # Freeze old mode-less pending requests before any later edit.
                if item["action"] == "run" and not item["arguments"].get("mode"):
                    item["arguments"]["mode"] = settings["mode"]
                atomic_json(path(state, item["request_id"]), item)
                if item.get("retry_at", 0) <= now:
                    eligible.append(item)
            # Least recently attempted first; full wins equal/new obligations.
            eligible.sort(key=lambda item: (max(item["created_at"], item.get("last_attempt_at", 0)),
                           item.get("attempts", 0) > 0,
                           0 if item.get("arguments", {}).get("mode") == "full-quiesced" else 1,
                           item["created_at"]))
            launched = []
            if eligible:
                item = eligible[0]
                item.update(status="launching", attempts=item["attempts"] + 1, last_attempt_at=now)
                atomic_json(path(state, item["request_id"]), item)
                worker_command = command_prefix + ["request-worker", item["request_id"], "--execute"]
                worker_input = None
                if database_context is not None:
                    context = {"_database_connection": database_context}
                    if framework_context is not None:
                        context["_framework_context"] = framework_context
                    worker_input = json.dumps(context).encode()
                pid = detach(worker_command, worker_input)
                item["worker"] = process_identity(pid)
                atomic_json(path(state, item["request_id"]), item)
                launched.append(item["request_id"])
            return {"launched": launched}


def _sync_schedules_v2(state, settings, now):
    target = state.root / "schedule.json"
    previous = None
    if target.exists() or target.is_symlink():
        private_file(target)
        previous = read_json(target)
        if not isinstance(previous, dict) or previous.get("schema_version") not in (1, 2):
            raise BackupError("private-state-permissions")
    old = previous.get("kinds", {}) if previous and previous["schema_version"] == 2 else {}
    result = {"schema_version": 2, "kinds": {}}
    for kind in ("full", "database"):
        fingerprint = schedule_fingerprint(schedule_settings(settings, kind))
        current = old.get(kind)
        if current is not None and (not isinstance(current, dict) or not isinstance(current.get("fingerprint"), str)
                or type(current.get("since")) not in (int, float) or not math.isfinite(current["since"])):
            raise BackupError("private-state-permissions")
        if current is None or current["fingerprint"] != fingerprint or current["since"] > now:
            current = {"fingerprint": fingerprint, "since": now}
        result["kinds"][kind] = current
    if result != previous:
        atomic_json(target, result)
    return result


def freeze_legacy_requests(state, mode):
    """Freeze pre-0.4 mode-less obligations before changing legacy defaults."""
    with state.lock('requests.lock'):
        for item in list_requests(state, history=False):
            if item.get('status') in ('pending', 'deferred') and item.get('action') == 'run' and not item.get('arguments', {}).get('mode'):
                item['arguments']['mode'] = mode
                atomic_json(path(state, item['request_id']), item)


def reconcile_coverage(state, envelope=None, locked=False, cheap_only=False):
    """Satisfy waiting slots with an available verified full generation.

    Capture supplies locked=True while holding the run lock. Other callers
    defer if that lock is busy. Proof and receipt publication share the lock
    with deletion; historical capture evidence alone cannot cover a new slot.
    Existing satisfied receipts and pending manual requests remain unchanged.
    Tick uses cheap_only to accept only current recorded local verification;
    anything needing archive/provider work remains eligible for a fresh backup.
    """
    try:
        with contextlib.nullcontext() if locked else state.lock():
            _reconcile_coverage(state, envelope, cheap_only)
    except BackupError as error:
        if error.code != "busy":
            raise


def _reconcile_coverage(state, envelope, cheap_only):
    from . import artifacts
    from .engine import verify
    from .storage import checked_remote
    fulls = [item for item in state.journals() if item.get("mode") == "full-quiesced"
             and item.get("capture_complete") and item.get("service_recovered")
             and not item.get("retained_deleted") and not artifacts.deleting(item)
             and item.get("database_coverage") and type(item.get("database_snapshot_lower_bound")) in (int, float)
             and math.isfinite(item["database_snapshot_lower_bound"])]
    epoch = read_json(state.root / 'schedule.json') if (state.root / 'schedule.json').exists() else {}
    current = epoch.get('kinds', {}).get('database')
    proofs = {}
    with state.lock("requests.lock"):
        for item in list_requests(state, history=False):
            if (item.get("schedule_kind") != "database" or not item.get("slot")
                    or item.get("status") not in ("pending", "deferred")):
                continue
            if current is not None and (item.get('schedule_fingerprint') != current['fingerprint'] or item.get('schedule_since') != current['since']):
                continue
            covering = None
            for run in fulls:
                if run["database_snapshot_lower_bound"] < item["slot_at"]:
                    continue
                run_id = run["run_id"]
                if run_id not in proofs:
                    proofs[run_id] = False
                    try:
                        if cheap_only:
                            with artifacts.open_archive(state, run_id, run) as artifact:
                                proofs[run_id] = (artifact.manifest.get("mode") == "full-quiesced"
                                                  and artifacts.verification_current(artifact))
                        else:
                            manifest = verify(state, run_id, show=True)
                            proofs[run_id] = manifest.get("mode") == "full-quiesced"
                    except BackupError:
                        pass
                    if not proofs[run_id] and not cheap_only and envelope is not None and run.get("remote_delivered"):
                        try:
                            proofs[run_id] = checked_remote(state, envelope, run, record=True).get("mode") == "full-quiesced"
                        except BackupError:
                            pass
                if proofs[run_id]:
                    covering = run
                    break
            if covering:
                item.update(status="satisfied", covered_by=covering["run_id"], finished_at=time.time())
                atomic_json(path(state, item["request_id"]), item)


def worker(state, envelope, request_id, envelope_loader=None, database_context=None):
    from .engine import capture, verify
    from .retention import delete_run, retention
    from .retrieval import retrieve
    from .presentation import destination_test_binding
    from .storage import deliver, destination_test, remote_state
    with state.lock("requests.lock"):
        item = read_request(state, request_id)
        if item["status"] != "launching":
            raise BackupError("request-not-launchable")
        item.update({"status": "running", "worker": process_identity(__import__("os").getpid())})
        atomic_json(path(state, request_id), item)
    tested = None
    try:
        action, arguments = item["action"], item["arguments"]
        if action == "run":
            if arguments.get("mode"):
                envelope["settings"]["mode"] = arguments["mode"]
            journal = captured_run(state, item)
            if journal is None:
                item["capture_attempts"] = item.get("capture_attempts", 0) + 1
                with state.lock("requests.lock"):
                    atomic_json(path(state, request_id), item)
                journal = capture(state, envelope, scheduled=bool(item.get("slot")), request_id=request_id,
                                  envelope_loader=envelope_loader, database_context=database_context)
            result = {"run_id": journal["run_id"], "local_complete": journal["local_complete"]}
            if journal.get("delivery_required", envelope["settings"]["destination"] == "s3"):
                resume_delivery(item, journal)
                # Persist the artifact identity before any provider work.
                with state.lock("requests.lock"):
                    atomic_json(path(state, request_id), item)
                action, arguments = item["action"], item["arguments"]
            reconcile_coverage(state, envelope)
        if action == "deliver":
            item["delivery_attempts"] = item.get("delivery_attempts", 0) + 1
            result = deliver(state, envelope, arguments["run_id"], envelope_loader=envelope_loader,
                             expected_scope=item.get("delivery_scope"))
        elif action == "verify":
            # Recording a verification needs the run lock; busy work defers.
            with state.lock():
                result = verify(state, arguments["run_id"], record=True, envelope=envelope)
        elif action == "retrieve":
            result = retrieve(state, envelope, arguments["run_id"], envelope_loader=envelope_loader)
        elif action == "delete":
            result = delete_run(state, envelope, arguments["run_id"], request_id, location=arguments.get("location", "all"), envelope_loader=envelope_loader)
        elif action == "retention":
            result = retention(state, envelope, bool(arguments.get("execute")), envelope_loader=envelope_loader)
        elif action != "run":
            with state.lock():
                # A failure belongs to the settings this test used. A test that never started has none.
                tested = envelope_loader() if envelope_loader else envelope
                result = destination_test(state, tested, locked=True)
        if action in ("run", "deliver"):
            from .cli import apply_automatic_retention
            apply_automatic_retention(state, envelope, result, envelope_loader=envelope_loader)
        item.update({"status": "complete", "result": result})
        item.pop("error", None)
        item.pop("retry_at", None)
    except BackupError as error:
        item["status"] = "deferred" if error.code in TRANSIENT_ERRORS else "failed"
        if item["action"] == "deliver":
            # Another try can't repair a copy S3 answered for.
            answered = error.code.startswith("remote-") and remote_state(error.code) in ("missing", "damaged")
            item["status"] = "failed" if answered else "deferred"
        elif item["action"] == "run" and error.code in CAPTURE_RETRY_ERRORS and item.get("capture_attempts", 0) < CAPTURE_ATTEMPTS:
            item["status"] = "deferred"
        if item["action"] == "run" and item.get("slot") and error.code == "extension-files-changed":
            item["status"] = "skipped"
        if error.code == "initial-maintenance-scheduled-skip":
            item["status"] = "skipped"
        item["error"] = error.code
        if tested is not None:
            item["result"] = destination_test_binding(state, tested)
        if item["action"] == "run" and error.code in TRANSIENT_ERRORS:
            # Waiting for admission did not consume a capture attempt.
            item["capture_attempts"] = max(0, item.get("capture_attempts", 0) - 1)
        if error.code in ("job-lock-busy", "job-coordination-unverified"):
            item.setdefault("job_wait_since", time.time())
        if item["status"] == "deferred":
            attempt = item.get("delivery_attempts", 0) if item["action"] == "deliver" else item.get("capture_attempts", 0)
            delay = 60 if error.code in TRANSIENT_ERRORS else min(3600, 60 * 2 ** min(max(0, attempt - 1), 6))
            item["retry_at"] = time.time() + delay
    item["finished_at"] = time.time()
    with state.lock("requests.lock"):
        atomic_json(path(state, request_id), item)
    return {"request_id": request_id, "status": item["status"], "error": item.get("error")}
