"""Local byte budget and free-space reserve for capture, encrypted spools and retrieval."""
import os
import pathlib
import shutil
import time

from . import artifacts
from .common import BackupError


def usage(path):
    total = 0
    for directory, _, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                total += (pathlib.Path(directory) / name).lstat().st_size
            except FileNotFoundError:
                pass
    return total


def storage_usage(state, settings, output_root=None, unreadable=None, journals=None):
    """Count all journaled private artifact directories across setting changes."""
    directories = [state.root]
    if settings.get("local_path"):
        directories.append(pathlib.Path(settings["local_path"]).resolve())
    if output_root:
        directories.append(pathlib.Path(output_root).resolve())
    for item in state.journals(unreadable=unreadable) if journals is None else journals:
        if not item.get("archive_path"):
            continue
        try:
            directories.append(artifacts.locations(state, item)[0])
        except BackupError:
            continue
    roots = []
    for directory in sorted(set(directories), key=lambda value: len(value.parts)):
        if not any(directory == root or root in directory.parents for root in roots):
            roots.append(directory)
    return sum(usage(directory) for directory in roots if directory.exists())


def space(state, settings, used=None):
    local = pathlib.Path(settings["local_path"]).resolve() if settings.get("local_path") else state.root
    output_limit(state, settings, local if local.exists() else None, used)


def output_limit(state, settings, output_root=None, used=None):
    """The bytes that still fit, and the code for whichever limit is reached first.

    A caller that already counted storage_usage passes it as used.
    """
    free = min(shutil.disk_usage(path).free for path in (state.root, output_root or state.root))
    used = storage_usage(state, settings, output_root) if used is None else used
    available, code = min((settings["local_byte_budget"] - used, "local-byte-budget-exceeded"),
                          (free - settings["minimum_free_bytes"], "disk-reserve-exceeded"))
    if available <= 0:
        raise BackupError(code)
    return int(available), code


class DiskReserve:
    """Cheap reserve checks; full history accounting belongs at boundaries."""
    def __init__(self, state, settings, directory):
        self.paths = set((state.root, pathlib.Path(directory)))
        if settings.get('local_path'):
            local = pathlib.Path(settings['local_path']).resolve()
            if local.exists():
                self.paths.add(local)
        self.reserve = settings['minimum_free_bytes']
        self.last_at = None
        self.last_bytes = 0

    def check(self, total, force=False):
        now = time.monotonic()
        if not force and self.last_at is not None and now - self.last_at < 1 and total - self.last_bytes < 64 * 1024**2:
            return
        for path in self.paths:
            if shutil.disk_usage(path).free < self.reserve:
                raise BackupError('disk-reserve-exceeded')
        self.last_at, self.last_bytes = now, total
