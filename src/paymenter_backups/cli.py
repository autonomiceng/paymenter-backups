import argparse
import contextlib
import json
import os
import pathlib
import re
import subprocess
import sys
import time

from . import __version__
from .artifacts import journal as artifact_journal, recorded_kind, stream
from .common import MODES, BackupError, State, atomic_json, safe_writer_cause, WRITER_CAUSE_CODES
from .config import DEFAULTS, bridge, load, load_policy, normalize, redact, validate, validate_database_context, validate_framework_context
from .engine import capture, destination, destination_location, export, plan, verifies_remotely, verify
from .maintenance import recover
from .presentation import overview, scheduler
from .requests import cancel, create, list_requests, terminal_destination_test, tick, worker
from .native_writer import run as run_native_writer
from .retention import delete_plan, delete_run, retention
from .retrieval import retrieve, retrieve_plan
from .slots import next_slot
from .storage import clean_environment, deliver


def native_writer_cause(stderr, stdout=b""):
    """Return a fixed cause for an Artisan writer failure, never raw output."""
    outputs = []
    for value in (stderr, stdout):
        if isinstance(value, bytes):
            value = value.decode("utf-8", errors="replace")
        if isinstance(value, str) and value:
            outputs.append(value)
    combined = "\n".join(outputs)
    if re.search(r'there are no commands defined in the ["\']?backups["\']? namespace', combined, re.IGNORECASE):
        return "command-not-registered"
    for output in outputs:
        try:
            refusal = json.loads(output)
        except (TypeError, ValueError):
            continue
        detail = refusal.get("detail") if isinstance(refusal, dict) else None
        if isinstance(detail, dict) and "writer_cause" in detail:
            cause = safe_writer_cause(detail.get("writer_cause"), fields=DEFAULTS)
            return cause if cause is not None else "unrecognized"
        code = refusal.get("error") if isinstance(refusal, dict) else None
        if isinstance(code, str) and code in WRITER_CAUSE_CODES:
            return code
    return "writer-exited-without-output" if not combined.strip() else "unrecognized"


def stdin_json():
    if sys.stdin.isatty():
        raise BackupError("json-stdin-required")
    data = sys.stdin.buffer.read(65537)
    if len(data) > 65536:
        raise BackupError("input-too-large")
    try:
        value = json.loads(data or b"{}")
        if not isinstance(value, dict):
            raise ValueError()
        return value
    except ValueError:
        raise BackupError("json-stdin-invalid") from None


def parser():
    result = argparse.ArgumentParser(description="Independent Paymenter backup CLI. Mutations are explicit; JSON output has no runtime secrets.")
    result.add_argument("--version", action="version", version=__version__)
    result.add_argument("--app", default=os.getcwd())
    result.add_argument("--private-root")
    result.add_argument("--bridge")
    result.add_argument("--php", default="/usr/bin/php")
    result.add_argument("--database-connection-stdin", action="store_true", help=argparse.SUPPRESS)
    commands = result.add_subparsers(dest="command", required=True)
    for name, verbs in (("config", ("show", "set", "validate", "check")), ("schedule", ("show", "set", "enable", "disable"))):
        sub = commands.add_parser(name)
        sub.add_argument("verb", choices=verbs)
        if name == "schedule":
            sub.add_argument("--kind", choices=("full", "database"))
    commands.add_parser("plan")
    sub = commands.add_parser("run")
    sub.add_argument("--execute", action="store_true")
    sub.add_argument("--mode", choices=tuple(MODES.values()))
    sub = commands.add_parser("list")
    sub.add_argument("--limit", type=int, default=30)
    sub.add_argument("--offset", type=int, default=0)
    commands.add_parser("status")
    sub = commands.add_parser("history-page", help="Read one page of terminal history without provider access")
    sub.add_argument("family", choices=("runs", "requests"))
    sub.add_argument("--limit", type=int, default=30)
    sub.add_argument("--offset", type=int, default=0)
    sub.add_argument("--ids", help="Comma-separated IDs within the selected history family")
    commands.add_parser("history-maintain", help="Apply local history retention without configuration or provider access")
    commands.add_parser("observe", help="Read independent scheduler and backup freshness checks")
    sub = commands.add_parser("overview", help="Whitelisted backup, task and readiness summary without paths or manifests")
    sub.add_argument("--offline", action="store_true", help="Skip configuration and readiness checks")
    commands.add_parser("init", help="Explicitly initialize owner-private installation state")
    sub = commands.add_parser("readiness", help="Report installation and schedule readiness")
    sub.add_argument("--prepare", action="store_true", help="Initialize private state and test local storage without enabling schedules")
    sub = commands.add_parser("verify")
    sub.add_argument("run_id")
    sub.add_argument("--show", action="store_true")
    sub.add_argument("--record", action="store_true", help="Record the verified archive identity, enabling admin download")
    sub = commands.add_parser("delete", help="Preview, or with --execute delete, one backup's owned copies")
    sub.add_argument("run_id")
    sub.add_argument("--execute", action="store_true")
    sub.add_argument("--location", choices=("local", "s3", "all"), default="all")
    sub = commands.add_parser("retrieve", help="Prepare an S3 backup for local download; --execute publishes the verified copy")
    sub.add_argument("run_id")
    sub.add_argument("--execute", action="store_true")
    sub = commands.add_parser("deliver")
    sub.add_argument("run_id")
    sub = commands.add_parser("retention")
    sub.add_argument("verb", choices=("plan", "apply"))
    commands.add_parser("destination-test")
    sub = commands.add_parser("requests")
    sub.add_argument("verb", choices=("list", "cancel", "create"))
    sub.add_argument("request_id", nargs="?")
    sub.add_argument("--limit", type=int, default=30)
    sub.add_argument("--offset", type=int, default=0)
    sub.add_argument("--action", choices=("run", "verify", "deliver", "retrieve", "retention", "destination-test", "delete"), default="run")
    sub = commands.add_parser("recover")
    sub.add_argument("verb", nargs="?", choices=("acknowledge",))
    sub.add_argument("--auto", action="store_true")
    sub.add_argument("--execute", action="store_true")
    sub.add_argument("--run", dest="run_id")
    sub = commands.add_parser("set-aside", help="Move one record that can't be read out of the way and say what to do next")
    sub.add_argument("record", help="runs/ID or requests/ID, as the Backups page shows it")
    sub = commands.add_parser("export")
    sub.add_argument("run_id")
    sub.add_argument("--output", required=True)
    sub = commands.add_parser("tick", help=argparse.SUPPRESS)
    sub.add_argument("--execute", action="store_true")
    sub.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)
    sub = commands.add_parser("artifact-stream", help=argparse.SUPPRESS)
    sub.add_argument("run_id")
    sub.add_argument("--actor", type=int)
    sub = commands.add_parser("request-worker", help=argparse.SUPPRESS)
    sub.add_argument("request_id")
    sub.add_argument("--execute", action="store_true")
    from .key_cli import add_parsers
    add_parsers(commands)
    return result


def native_settings(args, state, values, descriptors, actor=None, credentials_file=None):
    """Audited native rows in one transaction; inherited flocks prove the coordinator owns publication."""
    command = [args.php, str(state.app / "artisan"), "backups:config-set", "--defer-init",
               "--config-lock-fd=" + str(descriptors[0]), "--tick-lock-fd=" + str(descriptors[1]),
               "--coordination-root=" + str(state.root)]
    if credentials_file is not None:
        command.append("--credentials-file=" + credentials_file)
    if actor is not None:
        command.append("--actor=" + str(actor))
    try:
        writer_values = dict(values)
        database_context = getattr(args, "database_connection", None)
        if database_context is not None:
            writer_values["_database_connection"] = database_context
        framework_context = getattr(args, "framework_context", None)
        if framework_context is not None:
            writer_values["_framework_context"] = validate_framework_context(framework_context)
        input_bytes = json.dumps(writer_values).encode()
        if len(input_bytes) > 65536:
            raise BackupError("input-too-large")
        if database_context is None:
            result = run_native_writer(command, input_bytes, descriptors)
        else:
            result = run_native_writer(command, input_bytes, descriptors, database_context=database_context)
        if result.returncode:
            cause = native_writer_cause(result.stderr, result.stdout)
            try:
                refusal = json.loads(result.stderr)
                code = refusal.get("error") if isinstance(refusal, dict) else None
                field = refusal.get("field") if isinstance(refusal, dict) else None
            except (ValueError, UnicodeDecodeError):
                code, field = None, None
            if not isinstance(field, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", field) or field not in DEFAULTS:
                field = None
            if cause == "command-not-registered":
                raise BackupError("command-not-registered", detail={"writer_cause": cause})
            # The writer answers config-write-outcome-unknown from its transaction on, so any
            # other refusal came from its checks before it and wrote nothing.
            if isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,63}", code):
                raise BackupError("config-write-failed" if code == "config-coordination-required" else code,
                                  field=field, detail={"writer_cause": cause})
            raise BackupError("config-write-outcome-unknown", field=field, detail={"writer_cause": cause})
        output = json.loads(result.stdout)
        if not isinstance(output, dict) or output.get("ok") is not True:
            raise ValueError()
        return output
    except subprocess.TimeoutExpired:
        raise BackupError("config-write-outcome-unknown", detail={"writer_cause": "writer-timeout"}) from None
    except (OSError, ValueError):
        raise BackupError("config-write-outcome-unknown", detail={"writer_cause": "writer-process-failed"}) from None


def set_config(args, state, changes):
    credentials = changes.pop("credentials", None)
    actor = changes.pop("_actor", None)
    if actor is not None and (type(actor) is not int or actor <= 0):
        raise BackupError("config-invalid")
    if "settings" in changes and set(changes) != {"settings"}:
        raise BackupError("config-invalid")
    settings = changes.pop("settings", changes)
    if not isinstance(settings, dict):
        raise BackupError("config-invalid")
    permitted = set(DEFAULTS) | {"private_root"}
    if set(settings) - permitted:
        raise BackupError("config-invalid")
    # One deadline for all coordination locks. Neither native rows nor secrets
    # are read for publication before the authoritative locked baseline.
    deadline = time.monotonic() + 10
    def remaining():
        return max(0, deadline - time.monotonic())
    with state.lock("config.lock", timeout=10) as config_fd, state.lock("tick.lock", timeout=remaining()) as tick_fd, \
            (state.lock("credentials.lock", timeout=remaining()) if credentials is not None else contextlib.nullcontext()) as credential_fd:
        original = bridge(args, "read-settings")
        if "private_root" in settings and pathlib.Path(settings["private_root"] or state.app.parent / "paymenter-backups-private").resolve() != state.root:
            raise BackupError("private-root-move-refused")
        envelope = proposed(args, state, original, settings)
        from .commissioning import chosen_schedules, local_storage, require_ready
        kinds = chosen_schedules(original.get("settings", {}), envelope["settings"], settings)
        if kinds:
            # Current credentials are needed only when commissioning uploads.
            # New keys must first be saved with schedules Off, then tested.
            if envelope["settings"].get("upload_s3", envelope["settings"]["destination"] == "s3"):
                if credentials is not None:
                    raise BackupError("storage-untested")
                current = bridge(args)
                for key in ("credentials", "archive_encryption_credentials"):
                    envelope[key] = current.get(key, {})
            require_ready(state, envelope, kinds)
        # Setup can be saved while schedules are Off. Actual capture still
        # rechecks billing windows and job locks when queued work runs.
        State(state.app, state.root, initialize=True, extra_docroots=envelope["settings"]["extra_docroots"])
        local_storage_error = None
        try:
            local_storage(state, envelope, prepare=True)
        except (BackupError, OSError) as failure:
            if kinds:
                raise
            # A storage problem must not prevent turning schedules Off or
            # saving the repair. Report it with the saved settings.
            local_storage_error = failure.code if isinstance(failure, BackupError) else "local-storage-not-ready"
        # Nothing before the row transaction changes what workers read. New keys
        # go to a file no row names yet; the transaction's row naming it is the
        # switch, so a stopped Save leaves the old settings and keys or the new.
        name = None if credentials is None else bridge(args, "credentials-stage", credentials, lock_fd=credential_fd)["name"]
        values = {key: json.dumps(value) if isinstance(value, list) else value for key, value in settings.items()}
        try:
            native_settings(args, state, values, (config_fd, tick_fd), actor, credentials_file=name)
        except BackupError as refusal:
            # A definite refusal named no file. Its keys go too, or a first Save's would be found as the only ones.
            if name is not None and refusal.code != "config-write-outcome-unknown":
                (state.root / name).unlink(missing_ok=True)
            raise
        try:
            if name is not None:
                remove_unnamed_credentials(state, name)
            state.apply_policy(envelope["settings"], write=True)
            from .requests import _sync_schedule
            _sync_schedule(state, envelope["settings"], time.time())
            atomic_json(state.root / "configuration-advisory.json", {"schema_version": 1, "checked_at": time.time(), "valid": True})
        except Exception as failure:
            # The rows committed; staff see this as a Save to check, never as one not made.
            raise BackupError("config-write-outcome-unknown") from failure
    return {"updated": True, "credentials_updated": credentials is not None,
            **({"local_storage_error": local_storage_error} if local_storage_error else {})}


def remove_unnamed_credentials(state, name):
    """After the switch, delete key files no row names: the old one and any a stopped Save left."""
    for path in state.root.iterdir():
        if path.name != name and re.fullmatch(r"credentials(-[0-9a-f]{32})?\.json", path.name):
            path.unlink()
    descriptor = os.open(state.root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def with_history(state, family, args, records, unreadable):
    """Live records, one page of history, then {family, id, code} for each record that can't be read."""
    from .history import recent_page
    page = recent_page(state, family, args.limit, args.offset)
    return records + page['items'] + unreadable + [dict(error, family=family) for error in page['errors']]


UPDATE_WARNING = "The database update was unfinished. To go back, use only the full backup made just before the update."


def dispatch(args):
    clean_environment()
    args.app = str(pathlib.Path(args.app).resolve())
    args.private_root = args.private_root or str(pathlib.Path(args.app).parent / "paymenter-backups-private")
    args.bridge = args.bridge or str(pathlib.Path(args.app) / "extensions/Others/Backups/bridge.php")
    command = args.command
    args.database_connection = None
    args.framework_context = None
    args.command_input = None
    if getattr(args, "database_connection_stdin", False):
        request = stdin_json()
        context = request.pop("_database_connection", None)
        if context is None:
            raise BackupError("database-connection-invalid")
        args.database_connection = validate_database_context(context)
        if "_framework_context" in request:
            args.framework_context = validate_framework_context(request.pop("_framework_context"))
        args.command_input = request
    initialize = command == "init" or command == "readiness" and args.prepare or command == "config" and args.verb == "set" or command == "schedule" and args.verb != "show" or command == "run" and args.execute
    preliminary = bridge(args, "read-settings") if initialize else None
    if preliminary:
        preliminary["settings"] = {**DEFAULTS, **preliminary.get("settings", {})}
        # config set may repair malformed native scalars/optional lists. Its
        # locked authoritative baseline is normalized only after applying the
        # submitted repairs. The cold bridge still validates document roots
        # before State can use those privacy boundaries.
        if not (command == "config" and args.verb == "set"):
            normalize(preliminary["settings"])
    if command == "init" or command == "readiness" and args.prepare:
        # Refuse invalid settings before any identity is created.
        validate(preliminary, check_tools=command == "init")
    state = State(args.app, args.private_root, initialize=initialize,
                  extra_docroots=preliminary["settings"]["extra_docroots"] if preliminary else None)
    from .key_cli import COMMANDS as KEY_COMMANDS, dispatch as key_dispatch
    if command in KEY_COMMANDS:
        return key_dispatch(args, state, bridge, stdin_json)
    if command == "init":
        deadline = time.monotonic() + 10
        with state.lock("config.lock", timeout=10), state.lock("tick.lock", timeout=max(0, deadline - time.monotonic())):
            current = load(args, credential_free=True, coordinated=False)
            state.apply_policy(current["settings"], write=True)
            from .requests import _sync_schedule
            _sync_schedule(state, current["settings"], time.time())
        return {"initialized": True, "installation_uuid": state.uuid}
    if command == "observe":
        from .observation import check
        return check(state, load(args, credential_free=True, check_tools=False))
    if command == "readiness":
        from .commissioning import check
        with state.lock("config.lock", timeout=10, create=state.initialized):
            envelope = load(args, coordinated=False, check_tools=False)
            return check(state, envelope, prepare=args.prepare)
    if command == "overview":
        envelope, error = None, None
        if not args.offline:
            try:
                with state.lock("config.lock", timeout=10, create=state.initialized):
                    envelope = bridge(args)
                envelope["settings"] = {**DEFAULTS, **envelope.get("settings", {})}
                normalize(envelope["settings"])
            except BackupError as failure:
                envelope, error = None, failure.code
            if envelope is not None:
                try:
                    validate(envelope)
                    state.apply_policy(envelope["settings"])
                except BackupError as failure:
                    error = failure.code
                    envelope["validation_error"] = {"field": failure.field, "detail": failure.detail}
        return overview(state, envelope, error)
    if command == "artifact-stream":
        return stream_artifact(state, args)
    if command == "history-page":
        from .history import recent_page
        from .presentation import run_entry, request_entry
        page = recent_page(state, args.family, args.limit, args.offset, args.ids.split(',') if args.ids else None)
        page['items'] = [run_entry(state, item, set()) if args.family == 'runs' else request_entry(item) for item in page['items']]
        return page
    if command == "history-maintain":
        from .history import maintain
        return maintain(state)
    if command in ("status", "list"):
        unreadable = []
        journals = state.journals(unreadable=unreadable)
        if command == "list":
            records = with_history(state, 'runs', args, journals, unreadable)
            for item in records:
                if "run_id" in item and recorded_kind(state, item)[1]:  # A record that can't be read has only its id.
                    item["warning"] = UPDATE_WARNING
            return records
        return {"installation_uuid": state.uuid, "initialized": state.initialized, "runs": journals, "unreadable": unreadable,
                "unresolved": [item["run_id"] for item in journals if not item.get("service_recovered") and not item.get("recovery_acknowledged")],
                "maintenance": (state.app / "storage/framework/down").exists(), "requests": list_requests(state, history=False, unreadable=unreadable)}
    if command == "verify":
        item = artifact_journal(state, args.run_id)
        envelope = load(args) if verifies_remotely(item) else None
        if args.record:
            if not state.initialized:
                raise BackupError("installation-not-initialized")
            with state.lock():
                return verify(state, args.run_id, args.show, record=True, envelope=envelope)
        return verify(state, args.run_id, args.show, envelope=envelope)
    if command == "export":
        state.apply_policy(load_policy(args, bridge, state.uuid))
        return export(state, args.run_id, args.output)
    if command == "recover":
        if args.verb == "acknowledge" and not args.run_id:
            raise BackupError("run-id-required")
        return recover(state, args.execute, args.auto, args.run_id, args.verb == "acknowledge")
    if command == "set-aside":
        from .history import set_aside
        return set_aside(state, args.record)
    if command == "requests":
        if args.verb == "list":
            unreadable = []
            return with_history(state, 'requests', args, list_requests(state, history=False, unreadable=unreadable), unreadable)
        if args.verb == "cancel":
            if not args.request_id:
                raise BackupError("request-id-required")
            return cancel(state, args.request_id)
        if not state.initialized:
            raise BackupError("installation-not-initialized")
        return create(state, args.action, args.command_input if args.command_input is not None else stdin_json())
    if command == "config":
        if args.verb == "show":
            return redact(bridge(args))
        if args.verb == "set":
            return set_config(args, state, args.command_input if args.command_input is not None else stdin_json())
        if args.verb == "check":
            return check_config(args, state, args.command_input if args.command_input is not None else stdin_json())
        envelope = load(args)
        state.apply_policy(envelope["settings"])
        return {"valid": True}
    if command == "schedule":
        settings = load(args, credential_free=True)["settings"]
        if args.verb == "show":
            return {"timezone": settings["schedule_timezone"],
                    "schedules": {kind: {key.removeprefix(kind + "_"): value for key, value in settings.items() if key.startswith(kind + "_") and key in (kind + "_schedule", kind + "_time", kind + "_weekdays", "database_every_hours", "database_minute")}
                                  | {"next_at": next_slot(settings, kind=kind)} for kind in ((args.kind,) if args.kind else ("full", "database"))}}
        kind = args.kind
        if kind is None and args.verb != "disable":
            enabled = [kind for kind in ("full", "database") if settings[kind + "_schedule"] != "off"]
            if len(enabled) != 1:
                raise BackupError("schedule-kind-required")
            kind = enabled[0]
        if args.verb == "disable":
            changes = {key + "_schedule": "off" for key in ((kind,) if kind else ("full", "database"))}
        elif args.verb == "enable":
            changes = {kind + "_schedule": settings[kind + "_schedule"] if settings[kind + "_schedule"] != "off" else ("daily" if kind == "full" else "hourly")}
        else:
            values = args.command_input if args.command_input is not None else stdin_json()
            mapping = {"frequency": kind + "_schedule", "time": kind + "_time", "weekdays": kind + "_weekdays",
                       "timezone": "schedule_timezone"}
            if kind == "database":
                mapping.update(every_hours="database_every_hours", minute="database_minute")
            allowed = set(mapping.values())
            changes = {mapping.get(key, key): value for key, value in values.items()}
            if set(changes) - allowed:
                raise BackupError("schedule-field-invalid")
        return set_config(args, state, {"settings": changes})
    if command == "tick":
        if not args.execute:
            return {"execute_required": True}
        if not state.initialized:
            return {"initialized": False, "recovery": []}
        # Only Paymenter's scheduled event passes --scheduled. A manual tick keeps its check-in,
        # which readiness and the page read as proof the cron job or timer runs.
        now = time.time()
        atomic_json(state.root / "scheduler.json", {"schema_version": 1, "last_tick_at": now,
            "scheduled_tick_at": now if args.scheduled else scheduler(state)["scheduled_tick_at"]})
        recovery = recover(state, auto=True)
        if (state.app / "storage/framework/down").exists():
            return {"maintenance": True, "recovery": recovery}
    envelope = load(args)
    state.apply_policy(envelope["settings"])
    if command == "plan":
        return plan(state, envelope)
    if command == "run":
        if args.mode:
            envelope["settings"]["mode"] = args.mode
        if not args.execute:
            return plan(state, envelope)
        journal = capture(state, envelope, envelope_loader=lambda: load(args))
        result = {"run_id": journal["run_id"], "local_complete": True, "archive_path": journal["archive_path"]}
        if recorded_kind(state, journal)[1]:
            result["warning"] = UPDATE_WARNING
        envelope = load(args)
        if envelope["settings"]["destination"] == "s3":
            result.update(deliver(state, envelope, journal["run_id"], envelope_loader=lambda: load(args)))
        apply_automatic_retention(state, envelope, result, envelope_loader=lambda: load(args))
        return result
    if command == "deliver":
        result = deliver(state, envelope, args.run_id, envelope_loader=lambda: load(args))
        apply_automatic_retention(state, envelope, result, envelope_loader=lambda: load(args))
        return result
    if command == "retention":
        return retention(state, envelope, args.verb == "apply", envelope_loader=lambda: load(args))
    if command == "delete":
        if not args.execute:
            return delete_plan(state, envelope, args.run_id, location=args.location)
        return delete_run(state, envelope, args.run_id, location=args.location, envelope_loader=lambda: load(args))
    if command == "retrieve":
        return retrieve(state, envelope, args.run_id, envelope_loader=lambda: load(args)) if args.execute else retrieve_plan(state, envelope, args.run_id)
    if command == "destination-test":
        return terminal_destination_test(state, lambda: load(args))
    if command == "request-worker":
        if not args.execute:
            raise BackupError("execute-required")
        return worker(state, envelope, args.request_id, envelope_loader=lambda: load(args))
    if command == "tick":
        # sys.argv[0] is a release wrapper, preserving its isolated runtime paths.
        prefix = [envelope["tools"].get("python", sys.executable), "-I", str(pathlib.Path(sys.argv[0]).resolve()),
                  "--app", args.app, "--private-root", args.private_root, "--bridge", args.bridge, "--php", args.php]
        database_context = args.database_connection
        if database_context is not None:
            prefix.append("--database-connection-stdin")
        return tick(state, envelope, prefix, envelope_loader=lambda: load(args, coordinated=False),
                    database_context=database_context, framework_context=args.framework_context)
    raise BackupError("command-invalid")


def override_tools(envelope, changes, php):
    for name in ('python', 'php', 'dump', 'mysql', 'tar', 'gzip', 'gpg'):
        if name in changes:
            envelope.setdefault('tools', {})[name] = changes[name] or (php if name == 'php' else '')


def require_fresh_plaintext_ack(previous, changes):
    # Check only this scalar, so repairing an unrelated invalid JSON row does not
    # require successfully normalizing the old row.
    off = changes.get('s3_encryption') in (False, 0, '0', 'false', '')
    if not off:
        return
    encrypted = previous.get('s3_encryption', True) not in (False, 0, '0', 'false', '')
    if encrypted and changes.get('plaintext_offsite_acknowledged') not in (True, 1, '1', 'true'):
        raise BackupError('plaintext-offsite-acknowledgement-required', 'plaintext_offsite_acknowledged')


def check_config(args, state, changes):
    """Authoritative validation of proposed nonsecret settings; writes nothing."""
    settings = changes.get("settings") if set(changes) == {"settings"} else None
    if not isinstance(settings, dict):
        raise BackupError("config-invalid")
    permitted = set(DEFAULTS) | {"private_root", "python", "php", "dump", "mysql", "tar", "gzip"}
    if set(settings) - permitted:
        raise BackupError("config-invalid")
    proposed(args, state, bridge(args, "read-settings"), settings)
    return {"valid": True}


def proposed(args, state, original, settings):
    """The envelope a save of these settings would write, refused as the save refuses it."""
    from .commissioning import chosen_schedules
    saved = original.get("settings", {})
    require_fresh_plaintext_ack(saved, settings)
    envelope = {**original, "settings": {**DEFAULTS, **saved, **settings}}
    normalize(envelope["settings"])
    override_tools(envelope, settings, getattr(args, "php", envelope.get("tools", {}).get("php", "/usr/bin/php")))
    validate(envelope)
    state.apply_policy(envelope["settings"])
    path = envelope["settings"]["local_path"]
    if path and (path != {**DEFAULTS, **saved}["local_path"] or chosen_schedules(saved, envelope["settings"], settings)):
        # Capture's folder rule, for a new folder or a schedule this edit turns on or changes.
        destination(state, envelope, create=False)
    elif path:
        # A saved folder that went wrong stays an advisory, so schedules can still be turned Off.
        destination_location(state, envelope["settings"])
    return envelope


def stream_artifact(state, args):
    if os.isatty(1):
        raise BackupError("artifact-stream-pipe-required")
    if not state.initialized:
        raise BackupError("installation-not-initialized")
    outcome, size = "failed", 0
    try:
        result = stream(state, args.run_id, 1)
        outcome, size = "complete", result["size"]
        return None
    except BrokenPipeError:
        outcome = "interrupted"
        return None
    except BackupError as error:
        outcome = error.code
        raise
    finally:
        audit = {"at": time.time(), "event": "download", "run_id": args.run_id if isinstance(args.run_id, str) and len(args.run_id) <= 100 else None,
                 "actor": args.actor, "outcome": outcome, "bytes": size}
        descriptor = os.open(state.root / "audit.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            os.write(descriptor, (json.dumps(audit, sort_keys=True) + "\n").encode())
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def apply_automatic_retention(state, envelope, result, envelope_loader=None):
    try:
        with state.lock():
            if envelope_loader is not None:
                envelope = envelope_loader()
                state.apply_policy(envelope['settings'])
            if envelope["settings"]["automatic_retention"]:
                result["retention"] = retention(state, envelope, execute=True, locked=True)
    except BackupError as error:
        result["retention_error"] = error.code


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        result = dispatch(args)
        if args.command == "artifact-stream":
            return 0
        print(json.dumps(redact(result), sort_keys=True, indent=2))
        return 0
    except BackupError as error:
        result = {"error": error.code}
        if error.field is not None:
            result["field"] = error.field
        if error.detail:
            result["detail"] = error.detail
        print(json.dumps(result), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(json.dumps({"error": "operation-interrupted"}), file=sys.stderr)
        return 1
    except Exception:
        # Runtime errors must not disclose driver messages, SQL or credentials.
        print(json.dumps({"error": "operation-failed"}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
