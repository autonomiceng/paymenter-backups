"""Retrieval of a verified S3 copy into the owned local backup directory."""
import contextlib
import os
import re
import time
import uuid

from . import artifacts, storage
from .common import BackupError, json_bytes
from .engine import DiskReserve, check_archive, destination, output_limit, space, verify


def target_paths(state, envelope, item, *, create=False):
    """Only a stopped Get is bound to its original directory, where its files are removed."""
    if item.get("retrieve_work"):
        return artifacts.locations(state, item)[1:]
    folder = destination(state, envelope, create=create)
    return folder / (item["run_id"] + artifacts.ARCHIVE_SUFFIX), folder / (item["run_id"] + artifacts.MANIFEST_SUFFIX)


def target_refusal(state, envelope, item):
    try:
        paths = target_paths(state, envelope, item)
        if not item.get("retrieve_work") and any(os.path.lexists(path) for path in paths):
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
        refusal = {"scope-changed": "remote-scope-changed", "archive-key-unavailable": "archive-key-unavailable"}.get(readiness)
        refusal = refusal or target_refusal(state, envelope, item)
    return {"run_id": run_id, "refusal": refusal, "resuming": bool(item.get("retrieve_work")), "execute_required": True}


def remove_own(name, expected, directory_fd, temporary):
    """Remove a name a stopped Get made, only while it is still the file it made."""
    try:
        info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    # Until its work name is gone, a published file has two names.
    if expected is not None and artifacts.owned_file(info, links=(1, 2)) and (info.st_dev, info.st_ino) == (expected["device"], expected["inode"]):
        os.unlink(name, dir_fd=directory_fd)
    elif temporary:
        # A work file made before its identity was saved is still empty.
        if expected is not None or not artifacts.owned_file(info) or info.st_size != 0:
            raise BackupError("retrieve-spool-changed")
        os.unlink(name, dir_fd=directory_fd)


def cleanup_retrieve_work(state, item, location, directory_fd):
    """A Get that stopped starts again: its partial file, and any name it published, go first."""
    work = item.get("retrieve_work")
    if not work:
        return
    temporary = work.get("temporary", "")
    if not re.fullmatch(r"\.remote-[0-9a-f]{32}\.partial", temporary) or work.get("scope") != (item.get("remote") or {}).get("scope"):
        raise BackupError("retrieve-intent-invalid")
    for name, expected, is_temporary in ((temporary, work.get("identity"), True),
                                         (temporary + ".manifest", work.get("manifest_identity"), True),
                                         (location[1].name, work.get("identity"), False),
                                         (location[2].name, work.get("manifest_identity"), False)):
        remove_own(name, expected, directory_fd, is_temporary)
    os.fsync(directory_fd)
    item.pop("retrieve_work", None)
    state.save(item)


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
    """Give the checked file its final name beside its manifest, then record the local copy in one save."""
    work = item["retrieve_work"]
    check_saved(item, location, manifest)
    pending = work["temporary"] + ".manifest"
    descriptor = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory_fd)
    with os.fdopen(descriptor, "wb") as output:
        work["manifest_identity"] = artifacts.identity(os.fstat(descriptor))
        state.save(item)
        output.write(json_bytes(manifest))
        output.flush()
        os.fsync(output.fileno())
    try:
        os.link(work["temporary"], location[1].name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd, follow_symlinks=False)
        os.link(pending, location[2].name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd, follow_symlinks=False)
    except FileExistsError:
        raise BackupError("retrieve-local-copy-exists") from None
    os.unlink(pending, dir_fd=directory_fd)
    os.unlink(work["temporary"], dir_fd=directory_fd)
    os.fsync(directory_fd)
    record_local_copy(state, item, manifest)


def record_local_copy(state, item, manifest):
    item.update({"local_complete": True, "local_download_until": time.time() + 86400, "manifest": manifest})
    for key in ("local_pruned", "verification_error", "retrieve_work"):
        item.pop(key, None)
    state.save(item)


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
            cleanup_retrieve_work(state, item, location, directory_fd)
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
                    cleanup_retrieve_work(state, item, location, directory_fd)
        finally:
            os.close(directory_fd)
        verify(state, item["run_id"], record=True)
        return {"run_id": item["run_id"], "retrieved": True, "local_complete": True, "download_available_until": item["local_download_until"]}
