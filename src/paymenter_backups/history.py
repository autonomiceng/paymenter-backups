"""Local history of finished work for a window; replay keys outlive the payloads that expire."""
import calendar
import datetime
import hashlib
import json
import math
import os
import re
import stat
import time

from .common import BackupError, atomic_json, digest, private_file, read_json

# History shows finished work for this many calendar months.
WINDOW_MONTHS = 13
TERMINAL = frozenset({'complete', 'satisfied', 'cancelled', 'expired', 'skipped'})
OPEN = frozenset({'pending', 'deferred', 'launching', 'running'})
# A recent request's name also carries its action and status, so a search opens only the receipts it selects.
RECENT_NAMES = {'runs': re.compile(r'([0-9]{20})-([0-9]{20})-([A-Za-z0-9_-]{1,100})\.json'),
                'requests': re.compile(r'([0-9]{20})-([0-9]{20})-([A-Za-z0-9_-]{1,100})\.([a-z-]{1,40})\.([a-z-]{1,40})\.json')}
# What State.run_path accepts.
IDENTIFIER = re.compile(r'[A-Za-z0-9_-]{1,100}')
INTENTS = ('delivery_intent', 'retrieve_work', 'local_delete_intent',
           'remote_delete_intent', 'retention_delete_intent', 'staging_removal_intent', 'multipart')


def directory(path, create=False):
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise BackupError('private-state-permissions')
    return True


def layout(state, create=False):
    root = state.root / 'history'
    for path in (root, root / 'v1'):
        if not directory(path, create):
            return None
        if create:
            sync(path.parent)
    root /= 'v1'
    for family in ('request-keys', 'run-keys', 'recent-requests', 'recent-runs'):
        if not directory(root / family, create):
            return None
        if create:
            # Retry also flushes entries left by an interrupted mkdir sequence.
            sync(root)
    return root


def owned(state, path, family, identifier, checksum=None):
    private_file(path)
    if checksum is None:
        item = read_json(path)
    else:
        try:
            payload = path.read_bytes()
            if hashlib.sha256(payload).hexdigest() != checksum:
                raise BackupError('history-payload-conflict')
            item = json.loads(payload)
        except (OSError, ValueError, UnicodeError):
            raise BackupError('state-unreadable') from None
    if not belongs(state, item, family, identifier):
        raise BackupError('history-identity-mismatch')
    return item


def belongs(state, item, family, identifier):
    key = 'request_id' if family == 'requests' else 'run_id'
    return isinstance(item, dict) and item.get(key) == identifier and item.get('installation_uuid') == state.uuid


def replay(state, request_id):
    state.run_path(request_id)
    root = layout(state)
    if root is None:
        return None
    path = root / 'request-keys' / (request_id + '.json')
    if not path.exists() and not path.is_symlink():
        return None
    return owned(state, path, 'requests', request_id)


def cutoff(now, months):
    current = datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
    year, month = divmod(current.year * 12 + current.month - 1 - months, 12)
    return current.replace(year=year, month=month + 1,
                           day=min(current.day, calendar.monthrange(year, month + 1)[1])).timestamp()


def timestamp(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def recovered(item):
    receipt = item.get('recovery_acknowledged')
    return (item.get('service_recovered') is True or isinstance(receipt, dict)
            and timestamp(receipt.get('at')) and receipt.get('owner_uid') == os.getuid())


def unresolved(item):
    intent = item.get('delete_intent')
    return (not recovered(item) or any(key in item for key in INTENTS)
            or intent is not None and (not isinstance(intent, dict) or intent.get('completed') is not True)
            or bool(item.get('cleanup_error')))


def request_time(state, root, item, journals, latest_test):
    arguments, result = item.get('arguments', {}), item.get('result', {})
    if not isinstance(arguments, dict) or not isinstance(result, dict):
        return None, 'request-shape-unknown'
    if item.get('action') in ('verify', 'deliver', 'retrieve', 'delete') and not isinstance(arguments.get('run_id'), str):
        return None, 'request-shape-unknown'
    if item.get('status') in OPEN:
        return None, None
    if item.get('status') not in TERMINAL or item.get('action') not in (
            'run', 'verify', 'deliver', 'retrieve', 'retention', 'destination-test', 'delete'):
        return None, 'request-outcome-uncertain'
    if item['request_id'] == latest_test:
        return None, None
    references = {value for value in (arguments.get('run_id'), result.get('run_id'), item.get('covered_by')) if isinstance(value, str)}
    related = [row for row in journals if row.get('request_id') == item['request_id'] or row.get('run_id') in references]
    if any(unresolved(row) for row in related):
        return None, 'request-run-unresolved'
    known = {row['run_id'] for row in related}
    for run_id in references - known:
        state.run_path(run_id)
        path = root / 'run-keys' / (run_id + '.json')
        if path.exists() or path.is_symlink():
            owned(state, path, 'runs', run_id)
            known.add(run_id)
    if (item.get('action') == 'run' and item.get('status') == 'complete' and not (related or references & known)
            or references - known):
        return None, 'request-run-unknown'
    # An entry without a proven terminal time stays active.
    values = [item[key] for key in ('finished_at', 'updated_at') if key in item]
    if not values or not all(timestamp(value) for value in values):
        return None, 'request-time-unknown'
    return max(values), None


def run_time(item, requests):
    if unresolved(item):
        return None, 'run-work-unresolved'
    if item.get('retained_deleted') is not True:
        return None, None
    if item.get('local_complete') is not False or item.get('remote_delivered') is not False:
        return None, 'run-copy-unknown'
    if any(row.get('status') not in TERMINAL and (not isinstance(row.get('arguments', {}), dict) or row.get('arguments', {}).get('run_id') == item['run_id']
            or row.get('request_id') == item.get('request_id')) for row in requests):
        return None, 'run-request-open'
    deletion = item.get('deletion') or {}
    if not isinstance(deletion, dict):
        return None, 'run-time-unknown'
    values = [deletion.get('at'), item.get('updated_at')]
    if not all(timestamp(value) for value in values):
        return None, 'run-time-unknown'
    return max(values), None


def sync(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def move(source, target):
    # Both directories are on the private-state filesystem. Never copy/unlink.
    os.rename(source, target)
    sync(target.parent)
    sync(source.parent)


def archive(state, root, family, source, item, at):
    identifier = item['request_id' if family == 'requests' else 'run_id']
    selectors = f'.{item.get("action")}.{item.get("status")}' if family == 'requests' else ''
    name = f'{int(item["created_at"] * 1000000):020d}-{int(at * 1000000):020d}-{identifier}{selectors}.json'
    if not RECENT_NAMES[family].fullmatch(name):
        raise BackupError('history-name-invalid')
    key_family = 'request-keys' if family == 'requests' else 'run-keys'
    key_path = root / key_family / (identifier + '.json')
    checksum = digest(source)
    receipt = {key: item[key] for key in ('request_id', 'run_id', 'action', 'status', 'slot', 'created_at') if key in item}
    receipt.update(schema_version=1, installation_uuid=state.uuid, terminal_at=int(at * 1000000) / 1000000,
                   recent_name=name, sha256=checksum)
    if key_path.exists() or key_path.is_symlink():
        # A crash can leave both a replay receipt and the active payload. The
        # active payload still wins reads; the retry must match the receipt.
        if owned(state, key_path, family, identifier) != receipt:
            raise BackupError('history-key-conflict')
    else:
        atomic_json(key_path, receipt)
    target = root / ('recent-' + family) / name
    if target.exists() or target.is_symlink():
        owned(state, target, family, identifier)
        if digest(target) != checksum:
            raise BackupError('history-payload-conflict')
        raise BackupError('history-active-conflict')
    move(source, target)
    if family == 'runs':
        source.parent.rmdir()
        sync(source.parent.parent)


def expire(state, root, before, requests, unknown_requests, report):
    """Finished entries older than the window go. A backup's entry goes only while it still has no copy and no open work."""
    for family in ('requests', 'runs'):
        for entry in recent_index(state, family):
            if entry['terminal_at'] is None:
                report['damaged'].append({'family': family, 'id': None, 'code': 'history-name-invalid'})
                continue
            if entry['terminal_at'] >= before or family == 'runs' and unknown_requests:
                continue
            try:
                item = read_entry(state, family, entry)
                if family == 'runs' and run_time(item, requests)[0] is None:
                    continue
                path = root / ('recent-' + family) / entry['name']
                path.unlink()
                sync(path.parent)
                report['deleted'] += 1
            except (BackupError, OSError) as error:
                report['damaged'].append({'family': family, 'id': entry['id'],
                    'code': error.code if isinstance(error, BackupError) else 'history-io-failed'})


def maintain(state, now=None):
    """Take run then requests, or defer immediately when either is occupied."""
    if not state.initialized:
        return None
    now = time.time() if now is None else now
    try:
        with state.lock(), state.lock('requests.lock'):
            root = layout(state, create=True)
            report = {'schema_version': 1, 'at': now, 'archived': 0, 'deleted': 0,
                      'unclassified': [], 'damaged': []}
            journals, requests = [], []
            for family, paths, rows in (
                    ('runs', sorted((state.root / 'runs').glob('*/journal.json')), journals),
                    ('requests', sorted((state.root / 'requests').glob('*.json')), requests)):
                for path in paths:
                    identifier = path.parent.name if family == 'runs' else path.stem
                    try:
                        state.run_path(identifier)
                        directory(path.parent)
                        rows.append(owned(state, path, family, identifier))
                    except (BackupError, OSError) as error:
                        report['unclassified'].append({'family': family, 'id': identifier,
                            'code': error.code if isinstance(error, BackupError) else 'history-io-failed'})
            # An unreadable active request might reference any run. Keep all
            # runs when that relationship cannot be proved.
            unknown_requests = any(row['family'] == 'requests' for row in report['unclassified'])
            passing_tests = [item for item in requests if item.get('action') == 'destination-test'
                             and item.get('status') == 'complete' and isinstance(item.get('result'), dict)
                             and item['result'].get('verified') is True and timestamp(item.get('created_at'))]
            latest_test = max(passing_tests, key=lambda item: (item['created_at'], item['request_id']),
                              default={}).get('request_id')
            for family, rows in (('requests', requests), ('runs', journals)):
                for item in rows:
                    identifier = item['request_id' if family == 'requests' else 'run_id']
                    try:
                        at, reason = request_time(state, root, item, journals, latest_test) if family == 'requests' else run_time(item, requests)
                    except (BackupError, TypeError, AttributeError, ValueError):
                        at, reason = None, 'history-classification-unknown'
                    if family == 'runs' and unknown_requests:
                        at, reason = None, 'run-requests-unknown'
                    if reason:
                        report['unclassified'].append({'family': family, 'id': identifier, 'code': reason})
                    if at is None:
                        continue
                    if not timestamp(item.get('created_at')):
                        report['unclassified'].append({'family': family, 'id': identifier, 'code': 'history-time-unknown'})
                        continue
                    source = (state.root / 'requests' / (identifier + '.json') if family == 'requests'
                              else state.run_path(identifier) / 'journal.json')
                    try:
                        if family == 'runs' and {path.name for path in source.parent.iterdir()} != {'journal.json'}:
                            raise BackupError('run-work-remains')
                        archive(state, root, family, source, item, at)
                        report['archived'] += 1
                    except (BackupError, OSError) as error:
                        report['unclassified'].append({'family': family, 'id': identifier,
                            'code': error.code if isinstance(error, BackupError) else 'history-io-failed'})
            expire(state, root, cutoff(now, WINDOW_MONTHS), requests, unknown_requests, report)
            atomic_json(state.root / 'history-maintenance.json', report)
            return report
    except BackupError as error:
        if error.code != 'busy':
            raise
        return None


def recent_index(state, family):
    if family not in ('runs', 'requests'):
        raise BackupError('history-family-invalid')
    root = layout(state)
    if root is None:
        return []
    folder = root / ('recent-' + family)
    if not folder.exists():
        return []
    entries = []
    for path in folder.iterdir():
        match = RECENT_NAMES[family].fullmatch(path.name)
        if not match:
            entries.append({'id': None, 'created_at': 0, 'terminal_at': None, 'name': path.name})
            continue
        entries.append({'id': match[3], 'created_at': int(match[1]) / 1000000,
                        'terminal_at': int(match[2]) / 1000000, 'name': path.name})
        if family == 'requests':
            entries[-1].update(action=match[4], status=match[5])
    return sorted(entries, key=lambda row: (row['created_at'], row['id'] or ''), reverse=True)


def read_entry(state, family, entry):
    if entry['id'] is None:
        raise BackupError('history-name-invalid')
    root = layout(state)
    identifier = entry['id']
    key_family = 'request-keys' if family == 'requests' else 'run-keys'
    receipt = owned(state, root / key_family / (identifier + '.json'), family, identifier)
    path = root / ('recent-' + family) / entry['name']
    if receipt.get('recent_name') != path.name or not isinstance(receipt.get('sha256'), str):
        raise BackupError('history-payload-conflict')
    return owned(state, path, family, identifier, checksum=receipt['sha256'])


def recent_page(state, family, limit=30, offset=0, ids=None):
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise BackupError('history-page-invalid')
    entries = recent_index(state, family)
    if ids is not None:
        if len(ids) > 100:
            raise BackupError('history-page-invalid')
        for identifier in ids:
            state.run_path(identifier)
        entries = [entry for entry in entries if entry['id'] in ids]
    result = {'items': [], 'errors': [], 'total': len(entries), 'offset': offset, 'limit': limit}
    for entry in entries[offset:offset + limit]:
        try:
            result['items'].append(read_entry(state, family, entry))
        except (BackupError, OSError) as error:
            result['errors'].append({'id': entry['id'], 'code': error.code if isinstance(error, BackupError) else 'history-io-failed'})
    return result


def recent_path(state, family, identifier):
    root = layout(state)
    if root is None:
        return None
    key_family = 'request-keys' if family == 'requests' else 'run-keys'
    key = root / key_family / (identifier + '.json')
    if not key.exists() and not key.is_symlink():
        return None
    receipt = owned(state, key, family, identifier)
    name = receipt.get('recent_name')
    match = RECENT_NAMES[family].fullmatch(name) if isinstance(name, str) else None
    if match is None or match[3] != identifier:
        return None
    path = root / ('recent-' + family) / name
    if not path.exists() and not path.is_symlink():
        return None
    private_file(path)
    return path


def recent_record(state, family, identifier):
    path = recent_path(state, family, identifier)
    if path is None:
        return None
    return read_entry(state, family, {'id': identifier, 'name': path.name})


def set_aside(state, record, wait=5):
    """Move one damaged record, runs/ID or requests/ID, out of the engine's way. Its bytes stay in the data folder.

    The file's own content decides, read under the locks every writer of records holds. A record that is
    readable, or that can't be read for another reason, stays where it is.
    """
    from .maintenance import MARKERS
    def refuse(code, following):
        raise BackupError(code, detail={'next': following})
    family, _, identifier = record.partition('/')
    if family not in ('runs', 'requests') or not identifier or '/' in identifier or identifier.startswith('.'):
        refuse('record-not-found', 'Give the record as the Backups page shows it: runs/ID or requests/ID.')
    if not state.initialized:
        raise BackupError('installation-not-initialized')
    try:
        # A worker holds its own lock from its first read of a task to its last write, also between two steps.
        with state.lock('worker.lock', timeout=wait), state.lock(timeout=wait), state.lock('requests.lock', timeout=wait):
            if any(os.path.lexists(state.app / marker) for marker in MARKERS):
                refuse('maintenance-active', 'Bring the site back first. If a backup stopped it, this record may be the only one that says so: '
                       'https://github.com/autonomiceng/paymenter-backups/blob/main/docs/RECOVERY.md#recover-a-stopped-backup')
            path = state.root / family / identifier / 'journal.json' if family == 'runs' else state.root / family / (identifier + '.json')
            directory(path.parent)
            try:
                private_file(path)
                payload = path.read_bytes()
            except FileNotFoundError:
                refuse('record-not-found', 'Reload the Backups page. It names the record, if there still is one to set aside.')
            except OSError:
                refuse('record-read-failed', 'The server could not read the file. Check its disk, then run this again.')
            try:
                item = json.loads(payload.decode())  # As read_json does: loads() would accept more than UTF-8.
            except (ValueError, RecursionError):
                item = None
            if belongs(state, item, family, identifier) and IDENTIFIER.fullmatch(identifier):
                refuse('record-readable', 'Nothing was moved, because this record can be read. Reload the Backups page.')
            folder = state.root / 'set-aside'
            directory(folder, create=True)
            sync(state.root)
            # File systems limit a name by its bytes.
            name = os.fsencode(identifier)[:100].decode(errors='ignore')
            target = folder / f'{family}-{name}-{time.time_ns()}.json'
            move(path, target)
    except BackupError as error:
        if error.code == 'private-state-permissions':
            refuse(error.code, 'The site user must own the file and its folder, with permissions 600 and 700. Then reload the Backups page.')
        if error.code == 'busy':
            refuse('busy', 'A backup task is running. Nothing was moved. Run this again when it has ended.')
        raise
    return {'set_aside': str(target), 'next': (
        'Create a new backup. If you use S3, check on the Backups page that it arrived there. '
        'Files of the old one stay where they are, here or in S3, but Backups no longer lists them or cleans them up.'
        if family == 'runs' else
        'See on the Backups page what the task already did, and start it again if you still need it. '
        'Deleted backups are hidden there until you choose Show deleted. A scheduled backup can start again by itself.')}


def active_records(state, family, only=None, unreadable=None):
    """A concurrent terminal rename may disappear, never unresolved work. A refusal names its record.

    A caller that only shows records passes a list for the ones it can't read.
    """
    folder = state.root / family
    directory(folder)
    if only is not None:
        state.run_path(only)
    paths = folder.glob((only or '*') + ('/journal.json' if family == 'runs' else '.json'))
    rows = []
    for path in sorted(paths):
        identifier = path.parent.name if family == 'runs' else path.stem
        try:
            state.run_path(identifier)
            if family == 'runs':
                directory(path.parent)
            try:
                rows.append(owned(state, path, family, identifier))
            except (BackupError, FileNotFoundError):
                if path.exists() or path.is_symlink():
                    raise
                root = layout(state)
                if root is None:
                    raise
                key_family = 'run-keys' if family == 'runs' else 'request-keys'
                owned(state, root / key_family / (identifier + '.json'), family, identifier)
        except BackupError as error:
            if unreadable is None:
                error.detail = {'record': family + '/' + identifier}
                raise
            unreadable.append({'family': family, 'id': identifier, 'code': error.code})
    return rows
