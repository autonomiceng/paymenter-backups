"""Copy removal: retention, per-backup delete and staging removal.

Every removal journals its intent under the run lock and keeps a verified
survivor of the same backup kind. S3 clients, scope and remote proofs come
from storage.
"""
import contextlib
import json
import time

from . import artifacts, encryption, remote_artifacts, requests, storage
from .common import MODES, BackupError, TRANSIENT_ERRORS, atomic_json, json_bytes
from .engine import verify


def check_remote_once(state, envelope, item, checked):
    key = item["run_id"]
    if key in checked:
        if checked[key] is not None:
            raise BackupError(checked[key])
        return
    try:
        storage.checked_remote(state, envelope, item, record=True)
        checked[key] = None
    except BackupError as error:
        checked[key] = error.code
        raise


def staging_removal(state, envelope, item, remote_proven=False):
    """The same-run remote exception applies only to staging/expired retrieval.

    Intent precedes the manifest-first descriptor-relative unlinks. Every retry
    obtains a new remote proof; neither remote_delivered nor HEAD authorizes it.
    Caller holds run.lock; checked_remote is the encryption proof seam.
    """
    settings = envelope['settings']
    if settings['keep_local'] or not settings['upload_s3']:
        return False
    if item.get('local_download_until', 0) > time.time():
        return False
    if not item.get('local_complete') and not item.get('staging_removal_intent'):
        return False
    if artifacts.deleting(item) or item.get('local_delete_intent') or item.get('remote_delete_intent'):
        raise BackupError('staging-removal-conflict')
    if not item.get('remote_delivered') or not storage.scope_matches(state, envelope, item):
        raise BackupError('staging-removal-remote-proof-required')
    if not remote_proven:
        storage.checked_remote(state, envelope, item, record=True)
    manifest = storage.owned_manifest(state, item)
    intent = item.get('staging_removal_intent')
    # Verify present files before creating an intent; an absent file only counts
    # as a resumed unlink when a previous durable intent established ownership.
    checked = check_local(state, item, manifest, intent, 'staging-removal')
    if not intent:
        intent = {'at': time.time(), 'manifest': manifest, 'scope': storage.remote_scope(state, envelope)}
        item['staging_removal_intent'] = intent
        state.save(item)
    elif intent.get('scope') != storage.remote_scope(state, envelope) or intent.get('manifest') != manifest:
        raise BackupError('staging-removal-remote-proof-required')
    try:
        remove_local(state, item, checked, 'staging-removal')
        item.update(local_complete=False, staging_removed_at=time.time(),
                    local_pruned={'at': time.time(), 'reason': 'staging-removal'})
        item.pop('verification', None)
        item.pop('staging_removal_intent', None)
        item.pop('staging_removal_error', None)
        # Keep remote ownership/manifest and run identity; this is not Delete.
        finish_copy_state(state, item)
        return True
    except BackupError as error:
        item['staging_removal_error'] = error.code
        state.save(item)
        raise


def latest_remote_run(state, envelope, complete, mode=None):
    """Newest run delivered under the configured bucket and installation prefix."""
    if envelope["settings"]["destination"] != "s3":
        return None
    return next((item["run_id"] for item in complete if item.get("remote_delivered") and mode in (None, item.get("mode"))
                 and storage.scope_matches(state, envelope, item)
                 and (item.get("remote_observation") or {}).get("status") not in ("missing", "damaged")), None)


def check_local(state, item, manifest, intent, failure, check_content=True):
    """Check owned local files through the verified directory; absent files need intent.

    Returns the location and the full stat identity of each file present, so
    removal can refuse a file replaced after this check.
    """
    try:
        location = artifacts.locations(state, item)
    except BackupError:
        raise BackupError(failure + "-ownership-mismatch") from None
    seen = {}
    for name, kind in ((location[2].name, "manifest"), (location[1].name, "archive")):
        try:
            if kind == "manifest":
                try:
                    stored = json.loads(artifacts.read_owned(location, name, seen=seen))
                except ValueError:
                    stored = None
                if stored != manifest:
                    raise BackupError(failure + "-local-verification-failed")
            elif check_content and artifacts.digest_owned(location, name, seen=seen) != (manifest["archive"]["size"], manifest["archive"]["sha256"]):
                raise BackupError(failure + "-local-verification-failed")
            elif not check_content:
                artifacts.stat_owned(location, name, seen)
        except BackupError as error:
            if error.code == "artifact-missing":
                if not intent:
                    raise BackupError(failure + "-local-verification-failed") from None
                continue
            if error.code.startswith(failure):
                raise
            if error.code == "artifact-changed":
                raise BackupError(failure + "-local-verification-failed") from None
            raise BackupError(failure + "-ownership-mismatch") from None
    return location, seen


def remove_local(state, item, checked, failure):
    location, seen = checked
    try:
        # An unfinished upload goes first, while the saved intent still lets a removal that stops here run again.
        remote_artifacts.abandon(state, item)
        # Manifest first so an interrupted removal never advertises a restore point.
        artifacts.remove_owned(location, [location[2].name, location[1].name], seen)
    except BackupError as error:
        if error.code == "artifact-changed":
            raise BackupError(failure + "-local-verification-failed") from None
        raise BackupError(failure + "-ownership-mismatch") from None
    except OSError:
        raise BackupError(failure + "-local-delete-failed") from None


def available_runs(state, journals=None):
    return sorted((item for item in (state.journals() if journals is None else journals) if not item.get("retained_deleted")
                   and (item.get("local_complete") or item.get("remote_delivered") or item.get("local_delete_intent") or item.get("remote_delete_intent"))),
                  key=lambda item: item["created_at"], reverse=True)


def current(state, items):
    """Rereads each journal when a search reaches it, so finding a survivor reads the newest few, not every backup."""
    return (artifacts.journal(state, item["run_id"]) for item in items)


def recorded_group(state, item):
    """Keep unknown records out of cleanup. Backups predating the warning belong with unmarked copies."""
    mode = item.get('mode')
    if mode not in MODES.values():
        return None, None
    try:
        manifest = storage.owned_manifest(state, item)
    except BackupError:
        return None, None
    if manifest.get('mode') != mode:
        return None, None
    if 'pending_migrations' in manifest and manifest['pending_migrations'] is not True:
        return None, None
    return mode, 'pending_migrations' in manifest


def recorded_mode(state, item):
    return recorded_group(state, item)[0]


def local_survivor(state, items, excluded, checked=None, mode=None):
    if mode is not None:
        items = (item for item in items if recorded_mode(state, item) == mode)
    checked = {} if checked is None else checked
    for item in items:
        if item["run_id"] in excluded or not item.get("local_complete") or artifacts.deleting(item) or item.get("local_delete_intent"):
            continue
        try:
            key = item["run_id"]
            if key not in checked:
                try:
                    verify(state, key, record=True)
                    checked[key] = None
                except BackupError as error:
                    checked[key] = error.code
                    raise
            if checked[key] is not None:
                raise BackupError(checked[key])
            return item["run_id"]
        except BackupError:
            continue
    raise BackupError("delete-no-verified-local-survivor")


def remote_survivor(state, envelope, items, excluded, checked=None, mode=None):
    if mode is not None:
        items = (item for item in items if recorded_mode(state, item) == mode)
    checked = {} if checked is None else checked
    for item in items:
        if item["run_id"] in excluded or not item.get("remote_delivered") or artifacts.deleting(item) or item.get("remote_delete_intent"):
            continue
        if not storage.scope_matches(state, envelope, item):
            continue
        try:
            check_remote_once(state, envelope, item, checked)
            return item["run_id"]
        except BackupError:
            continue
    raise BackupError("delete-no-verified-s3-survivor")


def finish_copy_state(state, item):
    if not item.get("local_complete") and not item.get("remote_delivered") and not item.get("delivery_intent"):
        item["retained_deleted"] = True
    else:
        item.pop("retained_deleted", None)
    state.save(item)


def awaits_upload(item, settings):
    """With S3 on, cleanup leaves a copy here until it is in S3, unless cleanup itself removed the S3 copy."""
    return not (item.get("remote_delivered") or (
        not item.get("delivery_required")
        and (settings["destination"] != "s3" or (item.get("remote_pruned") or {}).get("reason") == "retention")))


def removal_intent(state, item, key, manifest, reason, request_id):
    intent = item.get(key)
    if not intent:
        intent = {"at": time.time(), "manifest": manifest, "reason": reason, "request_id": request_id}
        item[key] = intent
        item["manifest"] = manifest
        if reason == "retention":
            item["retention_delete_intent"] = intent
        state.save(item)
    return intent


def remove_remote(state, envelope, item, manifest, reason, request_id):
    """Only a full S3 read here can replace hashing the objects before removal."""
    if not storage.scope_matches(state, envelope, item):
        raise BackupError(reason + "-remote-scope-changed")
    remote = item.get("remote") or item["delivery_intent"]
    remote_format = remote_artifacts.format_of(remote)
    encrypted = remote_format == encryption.FORMAT
    bucket = envelope["settings"]["s3_bucket"]
    names = remote_artifacts.inventory(storage.prefix(state, envelope), item["run_id"], remote_format)
    if remote.get("bucket") != bucket or any(remote.get(k) != v for k, v in names.items()):
        raise BackupError(reason + "-ownership-mismatch")

    proved_now = False
    if reason == "retention" and not item.get("remote_delete_intent"):
        # A failed cleanup check leaves the copy available, with no deletion in progress.
        storage.checked_remote(state, envelope, item, record=True)
        proved_now = True
    intent = removal_intent(state, item, "remote_delete_intent", manifest, reason, request_id)
    if encrypted:
        if not proved_now and not intent.get("remote_verified"):
            if item.get("delivery_intent") and not item.get("remote_delivered"):
                remote_artifacts.check_pending_source(state, envelope, item, manifest)
            else:
                storage.checked_remote(state, envelope, item, record=True)
                proved_now = True
        remote_artifacts.validate_descriptor(remote["descriptor"], state.uuid, item["run_id"], remote)
        objects = [(remote["manifest_key"], remote["descriptor_digest"]),
                   (remote["recovery_key"], remote["recovery_ciphertext"]),
                   (remote["archive_key"], remote["archive_ciphertext"])]
    else:
        objects = [(remote["manifest_key"], remote_artifacts.digest(json_bytes(manifest))),
                   (remote["archive_key"], manifest["archive"])]

    s3 = storage.client(envelope)
    try:
        if not proved_now:
            # A saved proof allows missing objects on retry. It never covers replacement bytes.
            for key, expected in objects:
                observed = storage.hash_or_missing(s3, bucket, key, expected["size"])
                if observed is None and (intent.get("remote_verified") or item.get("delivery_intent")):
                    continue
                if observed != (expected["sha256"], expected["size"]):
                    raise BackupError(reason + "-remote-verification-failed")
        intent["remote_verified"] = True
        if encrypted:
            intent.update(verification_level="restore", objects=names)
        state.save(item)
        # Manifest first so an interrupted removal never advertises a restore point.
        for key, _ in objects:
            s3.delete_object(Bucket=bucket, Key=key)
        if encrypted:
            remote_artifacts.cleanup_spools(state, item, remote)
    except BackupError:
        raise
    except Exception:
        raise BackupError(reason + "-remote-delete-failed") from None


def remove_copy(state, envelope, item, location, reason, request_id=None):
    """Journal before removal. Return False if an upload needs the local copy."""
    manifest = storage.owned_manifest(state, item)
    key = "local_delete_intent" if location == "local" else "remote_delete_intent"
    if location == "s3":
        remove_remote(state, envelope, item, manifest, reason, request_id)
        item.update({"remote_delivered": False, "remote_pruned": {"at": time.time(), "reason": reason}})
        item["remote_observation"] = {"status": "none", "checked_at": time.time()}
        item.pop("remote_verification", None)
        item.pop("delivery_intent", None)
    else:
        if reason == "retention":
            # Hash before locking the queue. Unlink checks both file identities again.
            checked = check_local(state, item, manifest, item.get(key), reason)
            with state.lock("requests.lock"):
                if item["run_id"] in active_uploads(state):
                    return False
                removal_intent(state, item, key, manifest, reason, request_id)
                remove_local(state, item, checked, reason)
        else:
            intent = removal_intent(state, item, key, manifest, reason, request_id)
            checked = check_local(state, item, manifest, intent, reason, check_content=False)
            remove_local(state, item, checked, reason)
        item.update({"local_complete": False, "local_pruned": {"at": time.time(), "reason": reason}})
        item.pop("verification", None)
    item.pop(key, None)
    item.pop("retention_delete_intent", None)
    item["deletion"] = {"reason": "manual" if reason == "delete" else reason, "at": time.time(), "location": location, "request_id": request_id}
    finish_copy_state(state, item)
    return True


def active_uploads(state):
    """A queued upload owns its source before the worker writes delivery_intent."""
    return {job["arguments"]["run_id"] for job in requests.list_requests(state, history=False)
            if job.get("action") == "deliver" and job.get("status") in requests.ACTIVE}


def candidates(state, envelope, items, local_only):
    """Select from the latest observations without reading any backup contents."""
    settings = envelope["settings"]
    keep = settings["retention_keep"]
    local = [item for item in items if item.get("local_complete") or item.get("local_delete_intent")]
    remote = [item for item in items if (item.get("remote_delivered") or item.get("remote_delete_intent"))
              and storage.scope_matches(state, envelope, item)
              and ((item.get("remote_observation") or {}).get("status") not in ("missing", "damaged") or item.get("remote_delete_intent"))]
    policy = settings["s3_retention_policy"]
    remote_keep = keep if policy == "local-count" else settings["s3_retention_keep"]
    remote_old = remote[remote_keep:] if policy in ("local-count", "count") else ([item for item in remote if item["created_at"] < time.time() - settings["s3_retention_days"] * 86400] if policy == "age" else [])
    # Previews rely on durable observations and perform no provider reads.
    # S3 can expire before the local count does. Only completed automatic
    # pruning proves that a missing remote copy was deliberately retired.
    local_candidates = [item for item in local if (item in local[keep:] or item.get("local_delete_intent"))
                        and item.get("local_download_until", 0) <= time.time()
                        and not awaits_upload(item, settings)]
    if local_candidates:
        uploads = active_uploads(state)
        local_candidates = [item for item in local_candidates if item["run_id"] not in uploads]
    remote_candidates = [item for item in remote if (item in remote_old or item.get("remote_delete_intent"))
                         and item is not remote[0] and storage.scope_matches(state, envelope, item)] if remote else []
    if local_only:
        remote_candidates = []
    if not settings["keep_local"]:
        local_candidates = []
    return local, remote, local_candidates, remote_candidates


def _retention(state, envelope, execute, local_only, mode, journals):
    # Counts, age limits and verified survivors are independent for unfinished updates.
    # The S3 discovery pointer still spans every kind of backup.
    available = available_runs(state, journals)
    groups = {False: [], True: []}
    for item in available:
        kind, pending = recorded_group(state, item)
        if kind == mode:
            groups[pending].append(item)
    result = _retain_group(state, envelope, execute, local_only, mode, available, groups[False])
    if groups[True]:
        marked = _retain_group(state, envelope, execute, local_only, mode, available, groups[True])
        for key in ("keep", "local_delete", "remote_delete", "delete", "skipped", "damaged", "protected"):
            result[key].extend(marked[key])
        for location in ("local", "s3"):
            result["removed"][location].extend(marked["removed"][location])
    return result


def _retain_group(state, envelope, execute, local_only, mode, available, group):
    settings = envelope["settings"]
    keep = settings["retention_keep"]
    latest = latest_remote_run(state, envelope, group, mode)
    if execute and not local_only:
        for item in group:
            if item['run_id'] == latest and item.get('retention_delete_intent') and not artifacts.deleting(item):
                item.pop('retention_delete_intent')
                if (item.get('remote_delete_intent') or {}).get('reason') == 'retention':
                    item.pop('remote_delete_intent')
                state.save(item)
    items = [item for item in group if not artifacts.deleting(item) and not item.get("staging_removal_intent")]
    skipped = []
    damaged = []
    checked = {}
    checked_local = {}
    if execute and not local_only:
        for item in items:
            if not item.get("remote_delivered"):
                continue
            if not storage.scope_matches(state, envelope, item):
                skipped.append({"run_id": item["run_id"], "location": "s3", "code": "retention-remote-scope-changed"})
                continue
            try:
                observation = storage.observe_remote(state, envelope, item)
                if observation in ("missing", "damaged"):
                    skipped.append({"run_id": item["run_id"], "location": "s3", "code": "remote-copy-" + observation})
            except BackupError as error:
                skipped.append({"run_id": item["run_id"], "location": "s3", "code": error.code})
                item["retention_error"] = {"code": error.code, "location": "s3", "at": time.time()}
                state.save(item)

    # S3 presence can change which copies are due, even when local counts have not changed.
    local, remote, local_candidates, remote_candidates = candidates(state, envelope, items, local_only)
    due = bool(local_candidates or remote_candidates)
    healthy = []
    for item in items:
        if item.get('local_complete') and not item.get('local_delete_intent'):
            code = None
            if execute and not due:
                code = (item.get('verification_error') or {}).get('code')
            else:
                try:
                    # Only a preview can reuse a check bound to this file and manifest.
                    if execute or artifacts.download_state(state, item) != 'ready':
                        verify(state, item['run_id'], record=execute)
                except (BackupError, OSError) as error:
                    code = error.code if isinstance(error, BackupError) else 'retention-local-verification-failed'
                checked_local[item['run_id']] = code
            if code:
                damaged.append({'run_id': item['run_id'], 'code': code})
                skipped.append({'run_id': item['run_id'], 'location': 'local', 'code': code})
                continue
        healthy.append(item)
    if damaged:
        # A damaged copy neither counts toward the limit nor loses its other copy.
        items = healthy
        if due:
            local, remote, local_candidates, remote_candidates = candidates(state, envelope, items, local_only)
        else:
            local = [item for item in items if item.get("local_complete") or item.get("local_delete_intent")]
    result = {"keep": [item["run_id"] for item in local[:keep]],
              "local_delete": [item["run_id"] for item in local_candidates],
              "remote_delete": [item["run_id"] for item in remote_candidates],
              "delete": list(dict.fromkeys(item["run_id"] for item in remote_candidates + local_candidates)),
              "s3_policy": settings["s3_retention_policy"], "skipped": skipped, "damaged": damaged, "protected": [],
              "removed": {"local": [], "s3": []}, "execute_required": not execute}
    if not execute:
        return result
    protected_local = set()
    if local_candidates:
        for _ in range(keep):
            try:
                protected_local.add(local_survivor(state, current(state, group), protected_local, checked_local, mode))
            except BackupError:
                break
    # Presence observations repair lifecycle-stale discovery. Full archive
    # proof is reserved for removal candidates and the survivor they rely on.
    good_remote = next((item for item in remote if not item.get("remote_delete_intent")
                        and storage.found((item.get("remote_observation") or {}).get("status"))), None)
    if not local_only and settings["destination"] == "s3" and any(storage.scope_matches(state, envelope, item) for item in items):
        s3 = storage.client(envelope)
        pointer = storage.prefix(state, envelope) + "lastmanifest.json"
        try:
            overall = next((run for run in current(state, available) if run.get("remote_delivered") and storage.scope_matches(state, envelope, run) and not artifacts.deleting(run) and storage.found((run.get("remote_observation") or {}).get("status"))), None)
            if overall:
                storage.publish_pointer(state, s3, overall)
            elif not any(item.get("remote_delivered") and storage.scope_matches(state, envelope, item)
                         and (item.get("remote_observation") or {}).get("status") == "unknown" for item in current(state, available)):
                s3.delete_object(Bucket=settings["s3_bucket"], Key=pointer)
        except Exception:
            skipped.append({"run_id": None, "location": "s3", "code": "retention-pointer-update-failed"})
            # Keep remote candidates if discovery cannot be updated safely.
            remote_candidates = []
    # Remote first when both policies remove a copy: failure preserves local source.
    failed_remote = set()
    for item in remote_candidates:
        # An earlier candidate may have checked this copy as its survivor.
        item = artifacts.journal(state, item["run_id"])
        try:
            if good_remote and item["run_id"] == good_remote["run_id"]:
                result["protected"].append({"run_id": item["run_id"], "location": "s3", "code": "retention-last-good-s3-copy"})
                continue
            remote_survivor(state, envelope, current(state, group), {item["run_id"]}, checked, mode)
            if checked.get(item["run_id"]):
                raise BackupError(checked[item["run_id"]])
            remove_copy(state, envelope, item, "s3", "retention")
            result["removed"]["s3"].append(item["run_id"])
            item.pop("retention_error", None)
            state.save(item)
        except BackupError as error:
            failed_remote.add(item["run_id"])
            skipped.append({"run_id": item["run_id"], "location": "s3", "code": error.code})
            item["retention_error"] = {"code": error.code, "location": "s3", "at": time.time()}
            state.save(item)
    for item in local_candidates:
        item = artifacts.journal(state, item["run_id"])
        if item["run_id"] in protected_local or item["run_id"] in failed_remote:
            if item["run_id"] in protected_local:
                result["protected"].append({"run_id": item["run_id"], "location": "local", "code": "retention-last-good-local-copy"})
            continue
        try:
            local_survivor(state, current(state, group), {item["run_id"]}, checked_local, mode)
            # Removing only the local copy of an S3 backup requires current
            # full remote verification; expired pairs can be removed together.
            if settings["destination"] == "s3" and item.get("remote_delivered"):
                check_remote_once(state, envelope, item, checked)
            if not remove_copy(state, envelope, item, "local", "retention"):
                continue
            result["removed"]["local"].append(item["run_id"])
            item.pop("retention_error", None)
            state.save(item)
        except BackupError as error:
            skipped.append({"run_id": item["run_id"], "location": "local", "code": error.code})
            item["retention_error"] = {"code": error.code, "location": "local", "at": time.time()}
            state.save(item)
    if not local_only and settings["destination"] == "s3" and any(storage.scope_matches(state, envelope, item) for item in items):
        newest = next((item for item in current(state, available) if item.get("remote_delivered") and storage.scope_matches(state, envelope, item)
                       and not item.get("remote_delete_intent") and storage.found((item.get("remote_observation") or {}).get("status"))), None)
        try:
            if newest:
                storage.publish_pointer(state, s3, newest)
        except Exception:
            skipped.append({"run_id": None, "location": "s3", "code": "retention-pointer-update-failed"})
    return result


def save_summary(state, result):
    """A skip with no backup of its own stopped cleanup in S3, so no row gives its reason and the summary does."""
    codes = [skip["code"] for skip in result["skipped"] if skip["run_id"] is None]
    skipped = sorted({skip["run_id"] for skip in result["skipped"]} - {None})
    atomic_json(state.root / "retention.json", {"at": time.time(), "error": codes[0] if codes else None,
                                              "skipped": skipped,
                                              "local_removed": len(result["removed"]["local"]),
                                              "s3_removed": len(result["removed"]["s3"])})


def retention(state, envelope, execute=False, locked=False, local_only=False, envelope_loader=None, journals=None):
    """One lock covers cleanup and its summary. A local_only pass changes nothing in S3, so it leaves the last summary alone.

    A preview may pass the journals its caller just read; cleanup always reads its own.
    """
    journals = None if execute else journals
    with contextlib.nullcontext() if locked else state.lock(create=execute):
        try:
            if envelope_loader is not None:
                envelope = envelope_loader()
                state.apply_policy(envelope['settings'])
            result = _apply(state, envelope, execute, local_only, journals)
        except BackupError as error:
            if execute and not local_only and error.code not in TRANSIENT_ERRORS:
                atomic_json(state.root / "retention.json", {"at": time.time(), "error": error.code})
            raise
        if execute and not local_only:
            save_summary(state, result)
        return result


def _apply(state, envelope, execute, local_only, journals=None):
    results = {}
    staging = []
    skipped = []
    if not envelope['settings']['keep_local'] and envelope['settings']['upload_s3']:
        for item in available_runs(state, journals):
            if not item.get('local_complete') or not item.get('remote_delivered') or item.get('local_download_until', 0) > time.time():
                continue
            if recorded_mode(state, item) is None:
                continue
            if execute:
                try:
                    if staging_removal(state, envelope, item):
                        staging.append(item['run_id'])
                except BackupError as error:
                    skipped.append({'run_id': item['run_id'], 'location': 'local', 'code': error.code})
            elif storage.scope_matches(state, envelope, item) and not artifacts.deleting(item):
                staging.append(item['run_id'])
    for kind, mode in MODES.items():
        settings = dict(envelope['settings'], retention_keep=envelope['settings']['retention_keep_' + kind])
        for suffix in ('policy', 'keep', 'days'):
            settings['s3_retention_' + suffix] = settings['s3_retention_' + suffix + '_' + kind]
        results[kind] = _retention(state, dict(envelope, settings=settings), execute, local_only, mode, journals)
    result = {key: list(dict.fromkeys(value for part in results.values() for value in part[key]))
              for key in ('keep', 'local_delete', 'remote_delete', 'delete')}
    result['local_delete'] = list(dict.fromkeys(staging + result['local_delete']))
    result['delete'] = list(dict.fromkeys(staging + result['delete']))
    result.update(by_kind=results, staging_removal=staging,
                  damaged=[item for part in results.values() for item in part['damaged']],
                  skipped=skipped + [item for part in results.values() for item in part['skipped']],
                  protected=[item for part in results.values() for item in part['protected']],
                  removed={location: list(dict.fromkeys((staging if execute and location == 'local' else []) + [run for part in results.values() for run in part['removed'][location]])) for location in ('local', 's3')},
                  execute_required=not execute)
    for item in available_runs(state, journals):
        if recorded_mode(state, item) is None:
            result['skipped'].append({'run_id': item['run_id'], 'location': None, 'code': 'retention-mode-unknown'})
    return result


def delete_plan(state, envelope, run_id, request_id=None, location="all"):
    if location not in ("local", "s3", "all"):
        raise BackupError("delete-location-invalid")
    item = artifacts.journal(state, run_id)
    if recorded_mode(state, item) is None:
        return {"run_id": run_id, "refusal": "delete-mode-unknown", "execute_required": True}
    # The newest S3 object stays protected even if marked. Only unmarked
    # backups of the same type can justify removing another copy.
    items = []
    survivors = []
    for other in available_runs(state):
        mode, pending = recorded_group(state, other)
        if mode == item["mode"]:
            items.append(other)
            if not pending and other["run_id"] != run_id:
                survivors.append(other)
    target_local = location in ("local", "all") and bool(item.get("local_complete") or item.get("local_delete_intent"))
    target_remote = location in ("s3", "all") and bool(item.get("remote_delivered") or item.get("remote_delete_intent") or item.get("delivery_intent"))
    refusal = "artifact-deleted" if item.get("retained_deleted") else None
    if not refusal and not target_local and not target_remote:
        refusal = "run-incomplete"
    remote = None
    if target_remote:
        remote = {"bucket": (item.get("remote") or item.get("delivery_intent") or {}).get("bucket"), "in_configured_scope": storage.scope_matches(state, envelope, item)}
        if not refusal and not remote["in_configured_scope"]:
            refusal = "delete-remote-scope-changed"
    locals_ = [other["run_id"] for other in survivors if other.get("local_complete")
               and not other.get("local_delete_intent") and not other.get("verification_error") and not artifacts.deleting(other)]
    remotes = [other["run_id"] for other in survivors if other.get("remote_delivered")
               and not other.get("remote_delete_intent") and storage.scope_matches(state, envelope, other) and not artifacts.deleting(other)]
    if not refusal and target_local and not locals_:
        refusal = "delete-last-backup"
    if not refusal and target_remote and not remotes:
        refusal = "delete-last-s3-backup"
    if not refusal and target_remote and run_id == latest_remote_run(state, envelope, items):
        refusal = "delete-latest-remote-copy"
    if not refusal:
        for request in requests.list_requests(state, history=False):
            if request.get("request_id") != request_id and request.get("status") in requests.ACTIVE and request.get("arguments", {}).get("run_id") == run_id:
                refusal = "delete-conflict"
                break
    return {"run_id": run_id, "location": location, "local_copy": target_local, "remote_copy": remote,
            "survivors": locals_ if target_local else remotes, "local_survivors": locals_, "remote_survivors": remotes,
            "resuming": bool(artifacts.deleting(item) or item.get("local_delete_intent") or item.get("remote_delete_intent")),
            "refusal": refusal, "execute_required": True}


def delete_run(state, envelope, run_id, request_id=None, location="all", envelope_loader=None):
    with state.lock():
        if envelope_loader is not None:
            envelope = envelope_loader()
            state.apply_policy(envelope['settings'])
        try:
            return _delete_run(state, envelope, run_id, request_id, location)
        except BackupError as error:
            item = artifacts.journal(state, run_id)
            if artifacts.deleting(item) and item["delete_intent"].get("location", "all") == location:
                item["delete_intent"]["error"] = error.code
                state.save(item)
            raise


def _delete_run(state, envelope, run_id, request_id, location):
    item = artifacts.journal(state, run_id)
    if item.get("retained_deleted"):
        return {"run_id": run_id, "deleted": True, "already_deleted": True}
    preview = delete_plan(state, envelope, run_id, request_id, location)
    if preview["refusal"]:
        raise BackupError(preview["refusal"])
    survivor = None
    mode = item.get("mode")
    if preview["local_copy"]:
        try:
            candidates = (artifacts.journal(state, key) for key in preview["local_survivors"])
            survivor = local_survivor(state, candidates, {run_id}, mode=mode)
        except BackupError:
            raise BackupError("delete-no-verified-survivor") from None
    if preview["remote_copy"]:
        candidates = (artifacts.journal(state, key) for key in preview["remote_survivors"])
        remote_survivor(state, envelope, candidates, {run_id}, mode=mode)
    manifest = storage.owned_manifest(state, item)
    if not artifacts.deleting(item):
        item["delete_intent"] = {"at": time.time(), "manifest": manifest, "location": location, "request_id": request_id, "survivor": survivor}
        state.save(item)
    elif item["delete_intent"].get("location", "all") != location:
        raise BackupError("delete-location-changed")
    if preview["remote_copy"]:
        remove_copy(state, envelope, item, "s3", "delete", request_id)
    if preview["local_copy"]:
        remove_copy(state, envelope, item, "local", "delete", request_id)
    # Preserve the completed receipt; only an unfinished intent blocks use.
    item["delete_intent"]["completed"] = True
    finish_copy_state(state, item)
    return {"run_id": run_id, "location": location, "deleted": bool(item.get("retained_deleted")), "survivor": survivor}
