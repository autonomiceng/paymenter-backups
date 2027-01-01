"""Whitelisted overview for the administrator page and terminal summaries.

Output holds fixed codes, run and request IDs, timestamps, sizes, booleans
and configured nonsecret settings. It never includes artifact paths,
manifests, database grants, process identities, request results, stderr or
credential material.
"""
import datetime
import re
import time

from . import artifacts, retrieval
from .common import MODES, BackupError, private_file, read_json
from .disk import storage_usage
from .engine import plan
from .process import process_identity
from .requests import ACTIVE, iter_evidence, list_requests
from .slots import next_slot
from .retention import awaits_upload
from .storage import destination_test_binding, destination_test_current, destination_test_matches, found, remote_readiness

SAFE_CODE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")
REQUEST_HISTORY = 30


def code(value):
    if value is None or value is False:
        return None
    return value if isinstance(value, str) and SAFE_CODE.fullmatch(value) else "unknown"


def identifier(value):
    return value if isinstance(value, str) and SAFE_ID.fullmatch(value) else None


def number(value):
    return value if type(value) in (int, float) else None


def alive(item):
    recorded = item.get("process")
    return isinstance(recorded, dict) and type(recorded.get("pid")) is int and process_identity(recorded["pid"]) == recorded


def run_status(item, active_runs):
    if not item.get("service_recovered") and not item.get("recovery_acknowledged"):
        return "running" if alive(item) else "attention"
    if item.get("retained_deleted"):
        return "deleted"
    if artifacts.deleting(item):
        return "deleting" if ("delete", item["run_id"]) in active_runs else "delete-interrupted"
    if item.get("local_complete") or item.get("remote_delivered"):
        if not item.get("local_complete") and (item.get("remote_observation") or {}).get("status") in ("missing", "damaged"):
            return "damaged"
        return "damaged" if item.get("verification_error") and not item.get("verification") else "ready"
    if item.get("phase") == "failed":
        return "failed"
    return "running" if alive(item) else "interrupted"


def s3_copy(remote):
    """What a run entry says about its S3 copy, from its S3 state: there at all, and usable as it is.

    A copy whose recovery key is not on this server is in S3 and can't be used.
    """
    usable = found(remote)
    return {"in_s3": usable or remote == "archive-key-unavailable", "s3_usable": usable}


def run_entry(state, item, active_runs, envelope=None):
    status = run_status(item, active_runs)
    entry = {"run_id": item["run_id"], "created_at": number(item.get("created_at")),
             "finished_at": number(item.get("finished_at")), "mode": code(item.get("mode")),
             "status": status, "phase": code(item.get("phase")), "error": code(item.get("error")),
             "recovery_error": code(item.get("recovery_error")), "size": None, "download": None,
             "local": False, "remote": "none", "remote_error": None, "delivery_error": code(item.get("delivery_error")),
             "verified_at": None, "verification_source": None,
             "verification_error": code((item.get("verification_error") or {}).get("code")),
             "deleted_at": None, "deletion_reason": None, "request_id": identifier(item.get("request_id")),
             "awaits_upload": False, "in_s3": False, "s3_usable": False, "updates": identifier(item.get("updates"))}
    if artifacts.recorded_kind(state, item)[1]:
        entry["pending_migrations"] = True
    remote = item.get("remote") or item.get("delivery_intent") or {}
    from . import remote_artifacts
    try:
        entry["remote_format"] = remote_artifacts.format_of(remote) if remote else None
    except BackupError:
        entry["remote_format"] = None
    fingerprint = remote.get("key_fingerprint")
    entry["key_short"] = fingerprint[:16] if isinstance(fingerprint, str) and re.fullmatch("[0-9a-f]{64}", fingerprint) else None
    entry["ciphertext_size"] = number((remote.get("archive_ciphertext") or {}).get("size"))
    entry["remote_verification_level"] = code((item.get("remote_verification") or {}).get("level"))
    entry['staging_removal_error'] = code(item.get('staging_removal_error'))
    entry['staging_removal_pending'] = bool(item.get('staging_removal_intent'))
    entry["local_download_until"] = number(item.get("local_download_until"))
    entry["retention_error"] = code((item.get("retention_error") or {}).get("code"))
    entry["delete_error"] = code(item["delete_intent"].get("error")) if status == "delete-interrupted" else None
    entry["remote_checked_at"] = number((item.get("remote_observation") or {}).get("checked_at"))
    if item.get("local_complete") and not artifacts.deleted(item):
        entry["local"], download, entry["size"] = artifacts.local_copy(state, item)
        entry["download"] = code(download)
        # For the restore command on the page. An offline overview may be pasted into a ticket, so it names no folder.
        entry["path"] = item["archive_path"] if entry["local"] and envelope is not None else None
        if download not in ("ready", "verify") and status not in ("running", "attention"):
            entry["status"] = "damaged"
        entry["awaits_upload"] = envelope is not None and awaits_upload(item, envelope["settings"])
    verification = item.get("verification" if entry["local"] else "remote_verification")
    if isinstance(verification, dict):
        entry["verified_at"] = number(verification.get("verified_at"))
        entry["verification_source"] = code(verification.get("source"))
    intent = item.get("delete_intent") or item.get("retention_delete_intent")
    if entry["size"] is None and isinstance(intent, dict):
        entry["size"] = number(((intent.get("manifest") or {}).get("archive") or {}).get("size"))
    if item.get("remote_delivered"):
        entry["remote"] = code(remote_readiness(state, envelope, item))
        entry.update(s3_copy(entry["remote"]))
        entry["remote_error"] = code((item.get("remote_observation") or {}).get("error"))
        if entry["remote"] == "archive-key-unavailable":
            entry["remote_error"] = entry["remote"]
        if not entry["local"] and not artifacts.deleted(item):
            entry["size"] = number(((item.get("manifest") or {}).get("archive") or {}).get("size"))
            entry["download"] = (retrieval.target_refusal(state, envelope, item) or "retrieve") if envelope is not None and entry["s3_usable"] else None
            if envelope is not None and entry["in_s3"] and status in ("ready", "damaged"):
                entry["status"] = "ready"
    elif item.get("delivery_error") and status in ("ready", "damaged"):
        entry["remote"] = "failed"
    deletion = item.get("deletion")
    if isinstance(deletion, dict):
        entry["deleted_at"] = number(deletion.get("at"))
        entry["deletion_reason"] = code(deletion.get("reason"))
    elif status == "deleted":
        entry["deletion_reason"] = "retention"
    return entry


def request_entry(item):
    arguments = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
    result = item.get("result") if isinstance(item.get("result"), dict) else {}
    return {"request_id": identifier(item.get("request_id")), "action": code(item.get("action")),
            "status": code(item.get("status")), "created_at": number(item.get("created_at")),
            "finished_at": number(item.get("finished_at") or item.get("updated_at")),
            "attempts": number(item.get("attempts")), "error": code(item.get("error")),
            "run_id": identifier(arguments.get("run_id")), "mode": code(arguments.get("mode")),
            "scheduled": bool(item.get("slot")), "slot_at": number(item.get("slot_at")),
            "actor": arguments.get("actor") if type(arguments.get("actor")) is int else None,
            "location": code(arguments.get("location")),
            "result_run_id": identifier(result.get("run_id")),
            "schedule_kind": item.get("schedule_kind") if item.get("schedule_kind") in ("full", "database") else None,
            "covered_by": identifier(item.get("covered_by"))}


def storage_test(state, envelope, binding, work=None):
    """The storage test that counts: the newest finished one of the current destination, else the newest. That one shows
    its own error if it failed with no settings recorded, else the key problem, if any. A later failure ends an
    earlier pass. A waiting test ends nothing."""
    waiting, newest, result = False, {}, "none"
    if work is None:
        work = list_requests(state, history=False, unreadable=[])
    for item in iter_evidence(state, actions=("destination-test",), statuses=(*ACTIVE, "complete", "failed"), work=work):
        if item["status"] in ACTIVE:
            waiting = True
        elif destination_test_matches(item.get("result") or {}, binding):
            newest, result = item, "passed" if destination_test_current(state, envelope, item, item["result"], binding) else "failed"
            break
        elif not newest and item["status"] == "failed" and not (item.get("result") or {}).get("destination"):
            newest, result = item, "failed"
        elif not newest:
            newest, result = dict(item, error=(binding.get("key_status") or {}).get("code")), "stale"
    return {"state": result, "waiting": waiting, "at": number(newest.get("finished_at")), "error": code(newest.get("error"))}


def configuration(state, envelope, error, journals, work):
    """journals: every backup read just now. Without them each check reads its own, so an unreadable one refuses."""
    if envelope is None:
        return {"available": False, "valid": False, "error": code(error) or "unknown"}
    settings = envelope["settings"]
    destination_binding = destination_test_binding(state, envelope)
    encryption_key_status = destination_binding.get("key_status")
    from .maintenance import web_origin
    from .tools import checks
    tool_reports = envelope.get("tool_checks")
    # Validation can stop before emitting tool reports. Resolve capabilities for
    # the overview in that case so configuration errors do not become false
    # "tool not found" diagnostics.
    if not isinstance(tool_reports, dict):
        tool_reports = checks(envelope, capabilities=error is not None)
    local_path = settings.get("local_path") or str(state.root / "backups")
    result = {"available": True, "valid": error is None, "error": code(error),
              "extension_enabled": bool(settings.get("extension_enabled", True)),
              "destination": {"type": code(settings["destination"]), "local_path": local_path,
                              "s3_bucket": settings["s3_bucket"], "s3_region": settings["s3_region"],
                              "s3_endpoint": web_origin(settings["s3_endpoint"]) or "", "s3_prefix": settings["s3_prefix"],
                              "s3_path_style": bool(settings["s3_path_style"])},
              "retention": {"automatic": bool(settings["automatic_retention"])},
              "space": {"budget": settings["local_byte_budget"], "minimum_free": settings["minimum_free_bytes"], "used": None},
              # Booleans only. The key avoids names that public output redaction replaces.
              "saved_keys": {"s3": bool((envelope.get("credentials") or {}).get("access_key") and (envelope.get("credentials") or {}).get("secret_key"))},
              "billing": {"time": (envelope.get("billing") or {}).get("daily_time"), "timezone": (envelope.get("billing") or {}).get("timezone")},
              "admission": {}}
    validation = envelope.get("validation_error")
    field = validation.get("field") if isinstance(validation, dict) else None
    if isinstance(field, str) and field in settings:
        result["error_field"] = field
    from . import encryption
    namespace = envelope.get("archive_encryption_credentials") or {}
    records = namespace.get("keys") or {}
    active = records.get(namespace.get("active_fingerprint")) or {}
    pending = records.get(namespace.get("pending_fingerprint")) or {}
    selected = active or pending
    active_fp = (active.get("fingerprint") or {}).get("value")
    pending_fp = (pending.get("fingerprint") or {}).get("value")
    def short(value):
        return value[:16] if isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) else None
    try:
        binary, _ = encryption.tool(envelope)
        tool_status = {"ok": True, "path": binary, "code": None}
    except BackupError as failure:
        tool_status = {"ok": False, "path": None, "code": failure.code}
    result["encryption"] = {"enabled": encryption.enabled(envelope), "tool": tool_status,
        "key": {"state": "active" if active else "pending" if pending else "none", "short": short(active_fp or pending_fp),
                "source": selected.get("source") if selected.get("source") in ("generated", "passphrase") else None,
                "acknowledged": bool(active_fp and (active.get("acknowledgement") or {}).get("fingerprint") == active_fp),
                "created_at": number(selected.get("created_at")), "pending_short": short(pending_fp),
                # Nonsecret PBKDF2 identity (also in remote descriptors); the page acknowledges it.
                "pending_fingerprint": pending_fp if isinstance(pending_fp, str) and re.fullmatch("[0-9a-f]{64}", pending_fp) else None},
        "readiness_code": encryption.readiness(envelope, key_status=encryption_key_status)}
    from .discovery import cached, suggestions
    from .readiness import state_for, stores
    result['schedules'] = {'timezone': settings['schedule_timezone']}
    for kind in ('full', 'database'):
        result['schedules'][kind] = {'frequency': settings[kind + '_schedule'], 'time': settings[kind + '_time'],
                                    'weekdays': list(settings[kind + '_weekdays']), 'next_at': None}
        if kind == 'database':
            result['schedules'][kind].update(every_hours=settings['database_every_hours'], minute=settings['database_minute'])
        try:
            result['schedules'][kind]['next_at'] = next_slot(settings, kind=kind)
        except (BackupError, KeyError, ValueError):
            pass
    result['storage'] = {'keep_local': bool(settings['keep_local']), 'upload_s3': bool(settings['upload_s3']),
                         'local_path': local_path, 'default_local_path': str(state.root / 'backups'),
                         **{key: result['destination'][key] for key in ('s3_bucket', 's3_region', 's3_endpoint', 's3_prefix', 's3_path_style')}}
    for kind in ('full', 'database'):
        result['retention'][kind] = {'local_keep': settings['retention_keep_' + kind],
                                    **{'s3_' + suffix: settings['s3_retention_' + suffix + '_' + kind] for suffix in ('policy', 'keep', 'days')}}
    jobs = cached(state)
    try:
        import os, pwd
        user = pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        user = str(os.getuid())
    result['checks'] = {'jobs': {key: jobs.get(key) for key in ('checked_at', 'state', 'error', 'items')} |
                       {'suggestions': suggestions(state, envelope, jobs), 'crontab_user': user},
                       'stores': stores(envelope), 'tools': tool_reports,
                       'billing': billing_window(settings, envelope.get('billing', {}))}
    # Use the encryption module's delivery probe for the shared tool diagnostics.
    result['checks']['tools']['gpg'] = {
        'configured': settings.get('gpg', ''),
        'resolved': tool_status['path'], 'ok': tool_status['ok'], 'code': tool_status['code']}
    result['readiness'] = {}
    used = storage_usage(state, settings, journals=journals) if journals is not None else None
    for mode in MODES.values():
        proposed = dict(envelope, settings=dict(settings, mode=mode), tool_checks=tool_reports)
        try:
            proposed_plan = plan(state, proposed, jobs, encryption_key_status={'code': result['encryption']['readiness_code']},
                                 journals=journals, used=used)
            items = proposed_plan['readiness_items']
            admission = proposed_plan['admission_errors']
        except BackupError as failure:
            items = [{'code': code(failure.code), 'field': failure.field, 'detail': failure.detail}]
            admission = [code(failure.code)]
        if error:
            validation = envelope.get('validation_error', {})
            items.insert(0, {'code': code(error), 'field': validation.get('field'), 'detail': validation.get('detail', {})})
            admission = [code(error), *admission]
        result['admission'][mode] = list(dict.fromkeys(admission))
        result['readiness'][mode] = {'state': state_for(items), 'items': items}
    from .commissioning import check as installation_check
    result['installation'] = installation_check(state, envelope, inventory=jobs, mode_readiness=result['readiness'],
        storage_result=storage_test(state, envelope, destination_binding, work if state.initialized else None),
        encryption_key_status={'code': result['encryption']['readiness_code']}, used=used)
    if state.root.exists():
        used = storage_usage(state, settings, unreadable=[]) if used is None else used
        result["space"]["used"] = used
        result["space"]["state"] = "full" if used >= settings["local_byte_budget"] else "ok"
    result["retention"]["pending"] = {kind: {"local": None, "s3": None} for kind in ("full", "database")}
    result["retention"]["last_apply"] = None
    try:
        private_file(state.root / "retention.json")
        summary = read_json(state.root / "retention.json")
        result["retention"]["last_apply"] = {**{key: number(summary.get(key)) for key in ("at", "local_removed", "s3_removed")},
                                             "error": code(summary.get("error")), "skipped": [identifier(run) for run in summary.get("skipped", [])]}
    except (OSError, BackupError):
        pass
    if state.initialized and error is None:
        from .retention import retention
        from .storage import destination_id
        result["destination"]["id"] = destination_id(state, envelope)
        try:
            preview = retention(state, envelope, journals=journals)
            result['retention']['pending'] = {kind: {'local': len(part['local_delete']), 's3': len(part['remote_delete'])} for kind, part in preview['by_kind'].items()}
            journal_kinds = {item['run_id']: 'full' if item.get('mode') == 'full-quiesced' else 'database'
                             for item in (state.journals() if journals is None else journals)}
            for run_id in preview.get('staging_removal', []):
                kind = journal_kinds[run_id]
                if run_id not in preview['by_kind'][kind]['local_delete']:
                    result['retention']['pending'][kind]['local'] += 1
        except BackupError:
            pass
    return result


def billing_window(settings, billing):
    value = {'time': billing.get('daily_time'), 'timezone': billing.get('timezone'),
             'window_before': None, 'window_after': None}
    try:
        daily = datetime.datetime.strptime(value['time'], '%H:%M')
        from .maintenance import billing_window as protected
        # The page says when full backups won't start.
        before, after = protected(dict(settings, mode='full-quiesced'))
        value['window_before'] = (daily - datetime.timedelta(seconds=before)).strftime('%H:%M')
        value['window_after'] = (daily + datetime.timedelta(seconds=after)).strftime('%H:%M')
    except (TypeError, ValueError, OverflowError):
        pass
    return value


def scheduler(state):
    path = state.root / "scheduler.json"
    try:
        private_file(path)
        value = read_json(path)
        return {"last_tick_at": number(value.get("last_tick_at")), "scheduled_tick_at": number(value.get("scheduled_tick_at"))}
    except (OSError, BackupError, AttributeError):
        return {"last_tick_at": None, "scheduled_tick_at": None}


def recovered_capture_at(state, journals):
    return max((item.get("created_at", 0) for item in journals
                if item.get("capture_complete") and item.get("service_recovered") and not artifacts.recorded_kind(state, item)[1]), default=0)


def job_wait_overdue(state, requests, journals, now):
    # Keep the first contention time across superseded hourly slots. A successful
    # full checkpoint also resolves the missing database snapshot.
    latest = recovered_capture_at(state, journals)
    return any(item.get("action") == "run" and item.get("arguments", {}).get("mode") == "database-online"
               and (item.get("status") != "cancelled" or item.get("error") == "schedule-superseded")
               and latest < item.get("job_wait_since", now) <= now - 86400
               for item in requests)


def database_job_coordination(state):
    try:
        value = read_json(state.root / "job-coordination.json")
        if value.get("state") in ("absent", "verified", "unverified"):
            return {"state": value["state"], "checked_at": number(value.get("checked_at")), "error": code(value.get("error"))}
    except (OSError, BackupError):
        pass
    return {"state": "unknown", "checked_at": None, "error": None}


def overview(state, envelope=None, error=None):
    unreadable = []
    journals = state.journals(unreadable=unreadable) if state.initialized else []
    readable = journals if state.initialized and not unreadable else None
    # Both evidence searches need all current work, separate from the limited page of recent history.
    work = list_requests(state, history=False, unreadable=unreadable) if state.initialized else []
    from .history import recent_page, recent_index
    page = recent_page(state, 'requests') if state.initialized else {'items': [], 'errors': []}
    requests = work + page['items']
    active_runs = {(item.get("action"), (item.get("arguments") or {}).get("run_id")) for item in requests if item.get("status") in ACTIVE}
    runs = sorted((run_entry(state, item, active_runs, envelope) for item in journals), key=lambda item: item["created_at"] or 0, reverse=True)
    ordered = sorted((request_entry(item) for item in requests), key=lambda item: item["created_at"] or 0, reverse=True)
    active = [item for item in ordered if item["status"] in ACTIVE]
    recent = [item for item in ordered if item["status"] not in ACTIVE][:REQUEST_HISTORY]
    pending_s3 = [item for item in journals if item.get("local_complete") and not item.get("remote_delivered") and not item.get("remote_pruned") and not item.get("retained_deleted")]
    verified_remote = {item["run_id"] for item in journals if item.get("remote_verification")}
    # The header warns about the latest full capture, and Delete protects the newest
    # S3 copy. Neither fact makes a mid-update capture a recovery point.
    local = {row["run_id"] for row in runs if row["local"] and row["download"] == "ready"}
    remote = {row["run_id"] for row in runs if row["s3_usable"] and row["run_id"] in verified_remote}
    verified = [row for row in runs if row["run_id"] in local or row["run_id"] in remote]
    latest_full_pending = next((bool(row.get("pending_migrations")) for row in verified if row["mode"] == MODES["full"]), False)
    latest_s3 = next((row["run_id"] for row in verified if row["run_id"] in remote), None)
    local &= {item["run_id"] for item in journals if artifacts.recoverable(state, item, "local")}
    remote &= {item["run_id"] for item in journals if artifacts.recoverable(state, item, "s3")}
    last_good = {}
    for prefix, good in (("", local | remote), ("local_", local), ("s3_", remote)):
        for kind, mode in MODES.items():
            last_good[prefix + kind] = next((row["run_id"] for row in verified if row["mode"] == mode and row["run_id"] in good), None)
    for location, good in (("local", local), ("s3", remote)):
        last_good[location] = next((row["run_id"] for row in verified if row["run_id"] in good), None)
    from .history import TERMINAL
    # A request that finished before the last recovered capture cannot carry a later wait time.
    wait_evidence = iter_evidence(state, actions={'run'}, statuses=set(ACTIVE) | TERMINAL | {'failed'},
                                  terminal_after=recovered_capture_at(state, journals), work=work) if state.initialized else ()
    return {"schema_version": 1, "generated_at": time.time(), "initialized": state.initialized,
            "installation_uuid": state.uuid, "maintenance": (state.app / "storage/framework/down").exists(),
            "scheduler": scheduler(state) if state.initialized else {"last_tick_at": None, "scheduled_tick_at": None},
            "configuration": configuration(state, envelope, error, readable, work), "runs": runs,
            "last_good": last_good, "latest_full_pending": latest_full_pending, "latest_s3": latest_s3,
            "recent_runs": [{'run_id': row['id'], 'created_at': row['created_at']} for row in recent_index(state, 'runs') if row['id'] is not None] if state.initialized else [],
            "history_errors": page['errors'], "unreadable": unreadable,
            "job_wait_overdue": job_wait_overdue(state, wait_evidence, journals, time.time()),
            "database_job_coordination": database_job_coordination(state),
            "s3_pending": {"count": len(pending_s3) if envelope and envelope["settings"]["destination"] == "s3" else 0,
                           "oldest_at": min((number(item.get("created_at")) or 0 for item in pending_s3), default=None) if envelope and envelope["settings"]["destination"] == "s3" else None},
            "requests": active + recent}
