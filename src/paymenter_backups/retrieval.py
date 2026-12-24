"""Retrieval of a verified S3 copy into the owned local backup directory."""
import contextlib
import json
import os
import re
import stat
import time
import uuid

from . import artifacts, storage
from .common import BackupError
from .engine import DiskReserve, check_archive, destination, output_limit, space, verify


def target_paths(state, envelope, item, *, create=False):
    """Only an interrupted transfer is bound to its original directory."""
    if item.get("retrieve_intent") or item.get("retrieve_work"):
        return artifacts.locations(state, item)[1:]
    folder = destination(state, envelope, create=create)
    return folder / (item["run_id"] + artifacts.ARCHIVE_SUFFIX), folder / (item["run_id"] + artifacts.MANIFEST_SUFFIX)


def target_refusal(state, envelope, item):
    try:
        paths = target_paths(state, envelope, item)
        if not item.get("retrieve_intent") and any(os.path.lexists(path) for path in paths):
            return "retrieve-local-copy-exists"
    except BackupError as error:
        return error.code
    except OSError:
        return "local-storage-not-ready"


def retrieve_plan(state, envelope, run_id):
    item = artifacts.journal(state, run_id)
    if item.get("retained_deleted"):
        refusal = "artifact-deleted"
    elif item.get("local_complete") and artifacts.local_copy(state, item)[0]:
        refusal = "retrieve-local-copy-exists"
    elif not item.get("remote_delivered"):
        refusal = "remote-copy-unavailable"
    else:
        readiness = storage.remote_readiness(state, envelope, item)
        refusal = {"scope-changed": "remote-scope-changed", "unbound": "remote-location-unbound",
                   "archive-key-unavailable": "archive-key-unavailable"}.get(readiness)
        refusal = refusal or target_refusal(state, envelope, item)
    return {"run_id": run_id, "refusal": refusal, "resuming": bool(item.get("retrieve_intent")), "execute_required": True}


def complete_retrieval(state, item, manifest):
    item.update({"local_complete": True, "local_download_until": time.time() + 86400, "manifest": manifest})
    item.pop("local_pruned", None)
    item.pop("verification_error", None)
    item.pop("retrieve_intent", None)
    item.pop("retrieve_work", None)
    state.save(item)
    verify(state, item["run_id"], record=True)
    return {"run_id": item["run_id"], "retrieved": True, "local_complete": True, "download_available_until": item["local_download_until"]}


def cleanup_retrieve_work(state, item, directory_fd):
    work = item.get("retrieve_work")
    if not work:
        return
    name = work.get("temporary", "")
    if not re.fullmatch(r"\.remote-[0-9a-f]{32}\.partial", name) or work.get("scope") != (item.get("remote") or {}).get("scope"):
        raise BackupError("retrieve-intent-invalid")
    try:
        info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    except FileNotFoundError:
        info = None
    if info is not None:
        expected = work.get("identity")
        if (not artifacts.owned_file(info) or (expected is not None and (info.st_dev, info.st_ino) != (expected.get("device"), expected.get("inode")))
                or (expected is None and info.st_size != 0)):
            raise BackupError("retrieve-spool-changed")
        checked = artifacts.identity(info)
        current = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        if artifacts.identity(current) != checked:
            raise BackupError("retrieve-spool-changed")
        os.unlink(name, dir_fd=directory_fd)
        os.fsync(directory_fd)
    item.pop("retrieve_work", None)
    state.save(item)


def resume_retrieval(state, item, location, directory_fd):
    """Finish an already published, identity-bound archive after a worker crash."""
    intent = item.get("retrieve_intent")
    if not intent:
        return None
    try:
        descriptor = os.open(location[1].name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory_fd)
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(descriptor)
        expected = intent.get("archive") or {}
        current = artifacts.identity(info)
        # Hardlink publication changes ctime/nlink; all immutable source fields
        # and full bytes still must match the pre-publication receipt.
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink not in (1, 2) or any(current[key] != expected.get(key) for key in ("device", "inode", "size", "mtime_ns"))):
            raise BackupError("retrieve-local-copy-exists")
        manifest = intent["manifest"]
        artifacts.validate_manifest(state, item, manifest)
        artifact = artifacts.Artifact(item, manifest, descriptor, info)
        if artifact.digest() != manifest["archive"]["sha256"]:
            raise BackupError("retrieve-local-copy-changed")
        check_archive(artifact.reader, manifest)
        if not artifact.unchanged():
            raise BackupError("retrieve-local-copy-changed")
        temporary = intent.get("temporary", "")
        if not re.fullmatch(r"\.remote-[0-9a-f]{32}\.partial", temporary):
            raise BackupError("retrieve-intent-invalid")
        try:
            linked = os.stat(temporary, dir_fd=directory_fd, follow_symlinks=False)
            if (linked.st_dev, linked.st_ino) != (info.st_dev, info.st_ino):
                raise BackupError("retrieve-local-copy-changed")
            os.unlink(temporary, dir_fd=directory_fd)
        except FileNotFoundError:
            pass
        pending_name = temporary + ".manifest"
        try:
            pending_fd = os.open(pending_name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory_fd)
        except FileNotFoundError:
            pending_fd = None
        if pending_fd is not None:
            try:
                pending_info = os.fstat(pending_fd)
                expected_data = json.dumps(manifest, sort_keys=True, indent=2).encode() + b"\n"
                if (not stat.S_ISREG(pending_info.st_mode) or pending_info.st_uid != os.getuid()
                        or stat.S_IMODE(pending_info.st_mode) != 0o600 or pending_info.st_nlink not in (1, 2)
                        or pending_info.st_size != len(expected_data) or os.read(pending_fd, len(expected_data) + 1) != expected_data
                        or artifacts.identity(os.fstat(pending_fd)) != artifacts.identity(pending_info)):
                    raise BackupError("retrieve-local-copy-changed")
                current_pending = os.stat(pending_name, dir_fd=directory_fd, follow_symlinks=False)
                if artifacts.identity(current_pending) != artifacts.identity(pending_info):
                    raise BackupError("retrieve-local-copy-changed")
                os.unlink(pending_name, dir_fd=directory_fd)
            finally:
                os.close(pending_fd)
        try:
            if artifacts.read_manifest(state, item, location) != manifest:
                raise BackupError("retrieve-local-copy-changed")
        except BackupError as error:
            if error.code != "artifact-missing":
                raise
            name = ".retrieve-manifest-" + uuid.uuid4().hex
            try:
                manifest_fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory_fd)
                with os.fdopen(manifest_fd, "wb") as output:
                    output.write(json.dumps(manifest, sort_keys=True, indent=2).encode() + b"\n")
                    output.flush()
                    os.fsync(output.fileno())
                os.link(name, location[2].name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd, follow_symlinks=False)
            finally:
                try:
                    os.unlink(name, dir_fd=directory_fd)
                except FileNotFoundError:
                    pass
        os.fsync(directory_fd)
        return complete_retrieval(state, item, manifest)
    finally:
        os.close(descriptor)


def save_archive(state, envelope, item, location, directory_fd, archive, manifest):
    """Keep the archive S3 returns in a private, recorded file, within the space limits."""
    settings = envelope["settings"]
    available, code = output_limit(state, settings, location[0])
    if manifest["archive"]["size"] > available:
        raise BackupError(code)
    reserve = DiskReserve(state, settings, location[0])
    work = item["retrieve_work"] = {"temporary": ".remote-" + uuid.uuid4().hex + ".partial", "scope": item["remote"]["scope"], "identity": None}
    state.save(item)
    descriptor = os.open(work["temporary"], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=directory_fd)
    with os.fdopen(descriptor, "wb") as output:
        work["identity"] = artifacts.identity(os.fstat(descriptor))
        state.save(item)
        for chunk in iter(lambda: archive.read(artifacts.CHUNK), b""):
            output.write(chunk)
            output.flush()
            reserve.check(output.tell())
        os.fsync(descriptor)
        reserve.check(output.tell(), force=True)
    space(state, settings)


def check_saved(item, location, manifest):
    """Check the saved file through the current directory, so a replaced one is never published."""
    work = item["retrieve_work"]
    with artifacts.open_owned(location, work["temporary"]) as (descriptor, info):
        saved = artifacts.Artifact(item, manifest, descriptor, info)
        check_archive(saved.reader, manifest)
        if (info.st_dev, info.st_ino) != (work["identity"]["device"], work["identity"]["inode"]) or not saved.unchanged():
            raise BackupError("retrieve-spool-changed")
        return info


def publish(state, item, location, directory_fd, manifest):
    """Give the checked file its final name beside its manifest, or leave nothing behind."""
    temporary = item["retrieve_work"]["temporary"]
    info = check_saved(item, location, manifest)
    item["retrieve_intent"] = {"at": time.time(), "manifest": manifest, "archive": artifacts.identity(info),
                              "temporary": temporary, "scope": item["remote"]["scope"]}
    state.save(item)
    manifest_temporary = temporary + ".manifest"
    try:
        data = json.dumps(manifest, sort_keys=True, indent=2).encode() + b"\n"
        descriptor = os.open(manifest_temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory_fd)
        with os.fdopen(descriptor, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        try:
            os.link(temporary, location[1].name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd, follow_symlinks=False)
            os.link(manifest_temporary, location[2].name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd, follow_symlinks=False)
        except FileExistsError:
            raise BackupError("retrieve-local-copy-exists") from None
    except Exception:
        try:
            current = os.stat(location[1].name, dir_fd=directory_fd, follow_symlinks=False)
            if (current.st_dev, current.st_ino) == (info.st_dev, info.st_ino):
                os.unlink(location[1].name, dir_fd=directory_fd)
        except FileNotFoundError:
            pass
        raise
    finally:
        try:
            os.unlink(manifest_temporary, dir_fd=directory_fd)
        except FileNotFoundError:
            pass
    os.unlink(temporary, dir_fd=directory_fd)
    os.fsync(directory_fd)


def retrieve(state, envelope, run_id, envelope_loader=None):
    with state.lock():
        if envelope_loader is not None:
            envelope = envelope_loader()
            state.apply_policy(envelope['settings'])
        preview = retrieve_plan(state, envelope, run_id)
        if preview["refusal"]:
            raise BackupError(preview["refusal"])
        item = artifacts.journal(state, run_id)
        archive, manifest_path = target_paths(state, envelope, item, create=True)
        item.update(archive_path=str(archive), manifest_path=str(manifest_path))
        location = artifacts.locations(state, item)
        directory_fd = artifacts.open_directory(location[0])
        try:
            info = os.fstat(directory_fd)
            if (info.st_dev, info.st_ino) != location.key:
                raise BackupError("artifact-location-invalid")
            resumed = resume_retrieval(state, item, location, directory_fd)
            if resumed:
                return resumed
            cleanup_retrieve_work(state, item, directory_fd)
            for path in (location[1], location[2]):
                try:
                    os.stat(path.name, dir_fd=directory_fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                raise BackupError("retrieve-local-copy-exists")
            item["local_complete"] = False
            try:
                manifest = storage.checked_remote(state, envelope, item, record=True,
                    save=lambda archive, manifest: save_archive(state, envelope, item, location, directory_fd, archive, manifest))
                publish(state, item, location, directory_fd, manifest)
            except OSError:
                raise BackupError("local-storage-not-ready") from None
            finally:
                # Keep the first error. A file that can't be removed stays recorded for the next attempt.
                with contextlib.suppress(BackupError, OSError):
                    cleanup_retrieve_work(state, item, directory_fd)
        finally:
            os.close(directory_fd)
        return complete_retrieval(state, item, manifest)
