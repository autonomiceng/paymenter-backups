"""S3 configuration, scope, delivery and complete streamed object verification.

Retrieval lives in retrieval.py; retention, delete and staging removal live in
retention.py. Both use this module's S3 client, scope and remote proofs.
"""
import hashlib
import contextlib
import hmac
import json
import os
import time
import uuid

from . import artifacts, encryption, remote_artifacts
from .common import BackupError, atomic_json, read_json
from .engine import check_archive, verify

# What unpacking says about bytes that are not the backup.
CONTENT_ERRORS = frozenset(("archive-integrity-failed", "archive-unreadable", "archive-layout-invalid",
                            "archive-manifest-mismatch", "archive-payload-mismatch"))
DAMAGED = CONTENT_ERRORS | {"remote-copy-damaged", "remote-archive-size-mismatch", "remote-archive-checksum-mismatch",
                            "remote-object-too-large", "remote-descriptor-invalid"}
# Local space and key failures say nothing about the S3 copy.
LOCAL = frozenset(("local-byte-budget-exceeded", "disk-reserve-exceeded", "local-storage-not-ready", "archive-key-unavailable"))


def absent(error):
    return getattr(error, "response", {}).get("Error", {}).get("Code") in ("NoSuchKey", "404", "NotFound")


def read_error(error):
    """Name a failed S3 read. Errors raised here already say their cause."""
    if isinstance(error, BackupError):
        return error
    return BackupError("remote-copy-missing" if absent(error) else "remote-check-failed")


def remote_state(code):
    """What a failed check says about the S3 copy."""
    return "missing" if code == "remote-copy-missing" else "damaged" if code in DAMAGED else "unknown"


def save_check(state, item, error=None, proof=None):
    """Save what a check of the S3 copy found and return the copy's status.

    A full check (read, decrypt, compare) that works passes its proof. Any check
    with an error ends the proof. A look at sizes that finds nothing wrong
    changes no other check's result, except that a copy that came back is unchecked.
    """
    known = item.get("remote_observation") or {}
    if error is None and proof is None and known.get("error") and not item.get("remote_verification"):
        if known["error"] not in ("remote-copy-missing", "remote-copy-damaged"):
            return known["status"]
        error = BackupError("remote-copy-unknown")
    status = remote_state(error.code) if error else "delivered" if proof else "present"
    item["remote_observation"] = {"status": status, "checked_at": time.time(), **({"error": error.code} if error else {})}
    if error or proof:
        item["remote_verification"] = {} if error else {"verified_at": time.time(), **proof}
    # Cleanup's note about an S3 check is over once a check works.
    if error is None and (item.get("retention_error") or {}).get("code", "").startswith(("remote-", "archive-")):
        item.pop("retention_error")
    state.save(item)
    return status


def clean_environment():
    for name in list(os.environ):
        upper = name.upper()
        if upper.startswith(("AWS_", "BOTO_", "PYTHON", "OPENSSL_")) or upper in {
            "SSLKEYLOGFILE", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE",
            "CURL_CA_BUNDLE", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
        }:
            os.environ.pop(name, None)


def client(envelope):
    clean_environment()
    credentials = envelope.get("credentials", {})
    if not credentials.get("access_key") or not credentials.get("secret_key"):
        raise BackupError("s3-credentials-required")
    try:
        import boto3
        from botocore.config import Config
    except ImportError:
        raise BackupError("isolated-s3-sdk-missing") from None
    settings = envelope["settings"]
    config = Config(region_name=settings["s3_region"],
                    connect_timeout=settings["s3_timeout"], read_timeout=settings["s3_timeout"],
                    retries={"mode": "standard", "total_max_attempts": settings["s3_retries"]},
                    proxies={}, s3={"addressing_style": "path" if settings["s3_path_style"] else "virtual"},
                    request_checksum_calculation="when_required", response_checksum_validation="when_required")
    try:
        return boto3.session.Session().client("s3", config=config,
                    endpoint_url=settings["s3_endpoint"] or None, region_name=settings["s3_region"],
                    aws_access_key_id=credentials["access_key"], aws_secret_access_key=credentials["secret_key"],
                    aws_session_token=credentials.get("session_token") or None, verify=True)
    except Exception:
        raise BackupError("s3-client-failed") from None


def prefix(state, envelope):
    base = envelope["settings"]["s3_prefix"].strip("/")
    if any(part in ("", ".", "..") for part in base.split("/")) or "\\" in base:
        raise BackupError("s3-prefix-invalid")
    return base + "/" + state.uuid + "/"


def remote_scope(state, envelope):
    settings = envelope["settings"]
    return {"endpoint": settings["s3_endpoint"].rstrip("/"), "region": settings["s3_region"],
            "bucket": settings["s3_bucket"], "prefix": prefix(state, envelope), "path_style": bool(settings["s3_path_style"])}


def destination_id(state, envelope):
    value = remote_scope(state, envelope) if envelope["settings"]["destination"] == "s3" else {"local": envelope["settings"].get("local_path") or str(state.root / "backups")}
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:32]


def scope_matches(state, envelope, item):
    if envelope["settings"]["destination"] != "s3":
        return False
    remote = item.get("remote") or item.get("delivery_intent") or {}
    scope = remote_scope(state, envelope)
    return remote_artifacts.owned(remote, scope, item["run_id"])


def owned_manifest(state, item):
    manifest = item.get("manifest")
    if not isinstance(manifest, dict):
        intent = item.get("delete_intent") or item.get("retention_delete_intent") or {}
        manifest = intent.get("manifest")
    if not isinstance(manifest, dict):
        manifest = artifacts.read_manifest(state, item, artifacts.locations(state, item))
    artifacts.validate_manifest(state, item, manifest)
    return manifest


def found(status):
    """Whether a check's result says the S3 copy is there: read in full ("delivered") or seen by its sizes ("present")."""
    return status in ("delivered", "present")


def remote_readiness(state, envelope, item):
    if not item.get("remote_delivered"):
        return "none"
    if not (item.get("remote") or {}).get("scope"):
        return "unbound"
    if envelope is not None and not scope_matches(state, envelope, item):
        return "scope-changed"
    observation = item.get("remote_observation") or {}
    status = observation.get("status", "delivered")
    remote = item["remote"]
    if envelope is not None and found(status) and remote.get("format") == encryption.FORMAT:
        keys = (envelope.get("archive_encryption_credentials") or {}).get("keys") or {}
        if remote.get("key_fingerprint") not in keys:
            return "archive-key-unavailable"
    return status


def observe_remote(state, envelope, item):
    """Check sizes and the small description file. The archive stays unread."""
    remote = item.get("remote") or item["delivery_intent"]
    if remote_artifacts.format_of(remote) == encryption.FORMAT:
        objects = {remote["archive_key"]: remote["archive_ciphertext"], remote["recovery_key"]: remote["recovery_ciphertext"],
                   remote["manifest_key"]: remote["descriptor_digest"]}
    else:
        manifest = owned_manifest(state, item)
        objects = {remote["archive_key"]: manifest["archive"],
                   remote["manifest_key"]: remote_artifacts.digest(json.dumps(manifest, sort_keys=True, indent=2).encode() + b"\n")}
    s3 = client(envelope)
    try:
        for key, expected in objects.items():
            if s3.head_object(Bucket=remote["bucket"], Key=key)["ContentLength"] != expected["size"]:
                raise BackupError("remote-copy-damaged")
        description = objects[remote["manifest_key"]]
        if whole_hash(s3, remote["bucket"], remote["manifest_key"], description["size"]) != (description["sha256"], description["size"]):
            raise BackupError("remote-copy-damaged")
    except Exception as error:
        error = read_error(error)
        if remote_state(error.code) == "unknown":
            raise error from None
        return save_check(state, item, error)
    return save_check(state, item)


class RemoteReader:
    """Hash and bound each remote read, including bytes left after tar EOF."""
    def __init__(self, s3, remote, archive):
        try:
            self.body = s3.get_object(Bucket=remote["bucket"], Key=remote["archive_key"])["Body"]
        except Exception as error:
            raise read_error(error) from None
        self.expected = archive
        self.hasher = hashlib.sha256()
        self.size = 0

    def read(self, size=-1):
        maximum = min(1024 * 1024, self.expected["size"] - self.size + 1)
        try:
            data = self.body.read(maximum if size < 0 else min(size, maximum))
        except Exception as error:
            raise read_error(error) from None
        self.size += len(data)
        if self.size > self.expected["size"]:
            raise BackupError("remote-archive-size-mismatch")
        self.hasher.update(data)
        return data

    def tell(self):
        return self.size

    def __enter__(self):
        return self

    def __exit__(self, kind, value, traceback):
        try:
            # Unpacking can fail because of the bytes or the tools here. The rest of the bytes settle which.
            if kind is None or getattr(value, "code", None) in CONTENT_ERRORS | {"archive-decryption-failed"}:
                for _ in iter(lambda: self.read(1024 * 1024), b""):
                    pass
                if (self.size, self.hasher.hexdigest()) != (self.expected["size"], self.expected["sha256"]):
                    raise BackupError("remote-archive-checksum-mismatch")
        finally:
            self.body.close()


@contextlib.contextmanager
def open_plaintext(s3, remote, manifest):
    """Yield the archive stream of an unencrypted copy once its manifest in S3 matches."""
    expected = json.dumps(manifest, sort_keys=True, indent=2).encode() + b"\n"
    found = hash_or_missing(s3, remote["bucket"], remote["manifest_key"], artifacts.MANIFEST_LIMIT)
    if found != (hashlib.sha256(expected).hexdigest(), len(expected)):
        raise BackupError("remote-copy-missing" if found is None else "remote-copy-damaged")
    with RemoteReader(s3, remote, manifest["archive"]) as archive:
        yield archive


def checked_remote(state, envelope, item, record=False, save=None):
    """Read and check one whole S3 copy, encrypted or not, and return its manifest.

    Retrieval passes save(stream, manifest) to keep the plaintext it reads, and
    checks that file itself. Every other caller checks the archive in the stream.
    """
    remote = item.get("remote") or item.get("delivery_intent") or {}
    encrypted = remote_artifacts.format_of(remote) == encryption.FORMAT
    if not scope_matches(state, envelope, item):
        raise BackupError("remote-scope-changed" if (item.get("remote") or {}).get("scope") else "remote-location-unbound")
    manifest = owned_manifest(state, item)
    try:
        s3 = client(envelope)
        with (remote_artifacts.open_encrypted(state, envelope, item, s3, remote, manifest) if encrypted
                else open_plaintext(s3, remote, manifest)) as archive:
            if save is None:
                check_archive(lambda: contextlib.nullcontext(archive), manifest)
            else:
                try:
                    save(archive, manifest)
                except OSError:
                    raise BackupError("local-storage-not-ready") from None
    except Exception as error:
        error = read_error(error)
        if record and error.code not in LOCAL:
            save_check(state, item, error)
        raise error from None
    if record:
        save_check(state, item, proof={"source": "s3-verify", "sha256": manifest["archive"]["sha256"], "scope": remote["scope"],
                                       **({"level": "restore", "format": encryption.FORMAT, "key_fingerprint": remote["key_fingerprint"]} if encrypted else {})})
    return manifest


def whole_hash(s3, bucket, key, limit=None):
    body = s3.get_object(Bucket=bucket, Key=key)["Body"]
    result = hashlib.sha256()
    size = 0
    try:
        while True:
            chunk = body.read(min(1024 * 1024, limit - size + 1) if limit is not None else 1024 * 1024)
            if not chunk:
                break
            result.update(chunk)
            size += len(chunk)
            if limit is not None and size > limit:
                raise BackupError("remote-object-too-large")
    finally:
        body.close()
    return result.hexdigest(), size


def upload(s3, bucket, key, path, journal=None, state=None):
    opener = path if callable(path) else (lambda: open(path, "rb"))
    with opener() as stream:
        size = os.fstat(stream.fileno()).st_size
        if size <= 8 * 1024**2:
            s3.put_object(Bucket=bucket, Key=key, Body=stream, ContentLength=size)
            return
        # Explicit multipart journal ensures failures remain discoverable.
        upload_id = s3.create_multipart_upload(Bucket=bucket, Key=key)["UploadId"]
        if journal is not None:
            journal["multipart"] = {"bucket": bucket, "key": key, "upload_id": upload_id,
                                     "scope": journal["delivery_intent"]["scope"],
                                     "format": remote_artifacts.format_of(journal["delivery_intent"]),
                                     **({"key_fingerprint": journal["delivery_intent"]["key_fingerprint"]} if remote_artifacts.format_of(journal["delivery_intent"]) == encryption.FORMAT else {})}
            state.save(journal)
        parts = []
        try:
            number = 1
            part_bytes = max(8 * 1024**2, (size + 9998) // 9999)
            while True:
                chunk = stream.read(part_bytes)
                if not chunk:
                    break
                result = s3.upload_part(Bucket=bucket, Key=key, UploadId=upload_id,
                                        PartNumber=number, Body=chunk, ContentLength=len(chunk))
                parts.append({"PartNumber": number, "ETag": result["ETag"]})
                number += 1
            s3.complete_multipart_upload(Bucket=bucket, Key=key, UploadId=upload_id, MultipartUpload={"Parts": parts})
            if journal is not None:
                journal.pop("multipart", None)
                state.save(journal)
        except Exception:
            try:
                s3.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=upload_id)
                if journal is not None:
                    journal.pop("multipart", None)
                    state.save(journal)
            except Exception:
                pass
            raise


def recover_legacy_delivery_source(state, item):
    """Explicit delivery may recover a checked source from a legacy removal intent."""
    intent = item.get("retention_delete_intent")
    if not intent or item.get("copy_state_version") == 2 or item.get("retained_deleted"):
        return
    manifest = intent.get("manifest")
    artifacts.validate_manifest(state, item, manifest)
    location = artifacts.locations(state, item)
    with artifacts.open_owned(location, location[1].name) as (descriptor, info):
        artifact = artifacts.Artifact(item, manifest, descriptor, info)
        if info.st_size != manifest["archive"]["size"] or artifact.digest() != manifest["archive"]["sha256"]:
            raise BackupError("legacy-local-source-damaged")
        check_archive(artifact.reader, manifest)
        if not artifact.unchanged():
            raise BackupError("legacy-local-source-damaged")
    repaired = False
    try:
        if artifacts.read_manifest(state, item, location) != manifest:
            raise BackupError("legacy-local-source-damaged")
    except BackupError as error:
        if error.code != "artifact-missing":
            raise
        directory_fd = artifacts.open_directory(location[0])
        name = ".legacy-manifest-" + uuid.uuid4().hex
        try:
            current = os.fstat(directory_fd)
            if (current.st_dev, current.st_ino) != location.key:
                raise BackupError("artifact-location-invalid")
            descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory_fd)
            with os.fdopen(descriptor, "wb") as output:
                output.write(json.dumps(manifest, sort_keys=True, indent=2).encode() + b"\n")
                output.flush()
                os.fsync(output.fileno())
            try:
                os.link(name, location[2].name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd, follow_symlinks=False)
            except FileExistsError:
                raise BackupError("legacy-manifest-replaced") from None
            os.fsync(directory_fd)
            repaired = True
        finally:
            try:
                os.unlink(name, dir_fd=directory_fd)
            except FileNotFoundError:
                pass
            os.close(directory_fd)
    item.update({"manifest": manifest, "copy_state_version": 2, "local_complete": True,
                 "legacy_retention_recovery": {"at": time.time(), "metadata_repaired": repaired}})
    item.pop("retention_delete_intent", None)
    state.save(item)


def deliver(state, envelope, run_id, envelope_loader=None, expected_scope=None, bind=None):
    """Delivery and optional staging removal share one run-lock attempt.

    Refresh key selection under the lock. Staging cleanup always requires a
    complete current proof of the recorded format, including decryption.
    bind gets the destination under the lock. An upload prepared for another destination starts again for this one.
    """
    from .retention import staging_removal
    with state.lock():
        if envelope_loader is not None:
            envelope = envelope_loader()
        scope = remote_scope(state, envelope) if envelope['settings']['destination'] == 's3' else None
        if bind and scope:
            bind(scope)
        item = artifacts.journal(state, run_id)
        if expected_scope is not None and expected_scope != scope:
            if not item.get('remote_delivered'):  # The row shows why its upload ended.
                item['delivery_error'] = 'delivery-destination-changed'
                state.save(item)
            raise BackupError('delivery-destination-changed')
        if envelope['settings']['destination'] == 's3' and item.get('remote_delivered') and scope_matches(state, envelope, item):
            # Remote-only retries cannot require a local source.
            try:
                checked_remote(state, envelope, item, record=True)
            except BackupError:
                if not item.get('local_complete') or item.get('staging_removal_intent'):
                    raise
            else:
                staging_removal(state, envelope, item, remote_proven=True)
                item['delivery_required'] = False
                state.save(item)
                return {'run_id': run_id, 'remote_delivered': True, 'already_delivered': True,
                        'local_complete': item.get('local_complete', False)}
        # A request pinned elsewhere was refused above. The prepared files may be the only copy unless
        # the backup here is still the file its last full check read.
        if scope and not scope_matches(state, envelope, item) and artifacts.download_state(state, item) == 'ready':
            remote_artifacts.abandon(state, item)
        result = deliver_payload(state, envelope, run_id)
        item = artifacts.journal(state, run_id)
        if result.get('remote_delivered'):
            staging_removal(state, envelope, item)
            item['delivery_required'] = False
            state.save(item)
            result['local_complete'] = item.get('local_complete', False)
        return result


def deliver_payload(state, envelope, run_id):
    """Publish the frozen recorded format; caller holds run.lock."""
    item = artifacts.journal(state, run_id)
    if envelope['settings']['destination'] != 's3':
        return _deliver_plaintext(state, envelope, run_id, locked=True)
    remote = item.get('remote') or item.get('delivery_intent')
    if item.get('multipart') and not item['multipart'].get('scope'):
        raise BackupError('multipart-location-unbound')
    format = remote_artifacts.format_of(remote) if remote else (
        remote_artifacts.multipart_format(item['multipart']) if item.get('multipart') else
        encryption.FORMAT if encryption.enabled(envelope) else remote_artifacts.PLAINTEXT)
    if format == encryption.FORMAT:
        manifest = owned_manifest(state, item) if item.get('remote_delivered') else verify(state, run_id, show=True)
        item = artifacts.journal(state, run_id)
        try:
            return remote_artifacts.deliver(state, envelope, item, manifest)
        except BackupError as error:
            item['delivery_error'] = error.code
            state.save(item)
            raise
    if not item.get('remote_delivered') and (encryption.enabled(envelope) or not envelope['settings'].get('plaintext_offsite_acknowledged')):
        raise BackupError('legacy-plaintext-delivery-blocked')
    return _deliver_plaintext(state, envelope, run_id, locked=True)


def _deliver_plaintext(state, envelope, run_id, locked=False):
    with contextlib.nullcontext() if locked else state.lock():
        source = artifacts.journal(state, run_id)
        old = source.get("multipart")
        if old and envelope["settings"]["destination"] == "s3":
            if not old.get("scope"):
                raise BackupError("multipart-location-unbound")
            if (old["scope"] != remote_scope(state, envelope) or old.get("bucket") != envelope["settings"]["s3_bucket"]
                    or old.get("key") != prefix(state, envelope) + run_id + ".tar.gz"):
                raise BackupError("multipart-destination-mismatch")
        recover_legacy_delivery_source(state, source)
        manifest = verify(state, run_id, show=True)
        journal = artifacts.journal(state, run_id)
        if envelope["settings"]["destination"] != "s3":
            return {"run_id": run_id, "local_complete": True, "remote_delivered": False}
        bucket = envelope["settings"]["s3_bucket"]
        base = prefix(state, envelope)
        archive_key, manifest_key = base + run_id + ".tar.gz", base + run_id + ".manifest.json"
        encoded = json.dumps(manifest, sort_keys=True, indent=2).encode() + b"\n"
        target = {"bucket": bucket, "archive_key": archive_key, "manifest_key": manifest_key,
                  "scope": remote_scope(state, envelope)}
        proof = {"source": "s3-delivery", "sha256": manifest["archive"]["sha256"], "scope": target["scope"]}
        recorded = journal.get("delivery_intent") or journal.get("remote")
        if recorded:
            if any(recorded.get(key) != target[key] for key in ("bucket", "archive_key", "manifest_key")) or (recorded.get("scope") and recorded["scope"] != target["scope"]):
                raise BackupError("delivery-destination-changed")
            if not recorded.get("scope"):
                journal["legacy_remote_location_unrecorded"] = True
        s3 = client(envelope)
        journal["manifest"] = manifest
        journal["delivery_intent"] = target
        state.save(journal)
        try:
            # Retried delivery first disposes of explicitly recorded unfinished work.
            old = journal.get("multipart")
            if old:
                if old.get("scope") != target["scope"] or old["bucket"] != bucket or old["key"] != archive_key:
                    raise BackupError("multipart-destination-mismatch")
                try:
                    s3.abort_multipart_upload(Bucket=bucket, Key=archive_key, UploadId=old["upload_id"])
                except Exception as error:
                    if getattr(error, "response", {}).get("Error", {}).get("Code") != "NoSuchUpload":
                        raise
                journal.pop("multipart")
                state.save(journal)
            if journal.get("remote_delivered") and journal.get("remote", {}).get("bucket") == bucket and journal["remote"].get("archive_key") == archive_key:
                try:
                    verified = whole_hash(s3, bucket, archive_key, limit=manifest["archive"]["size"]) == (manifest["archive"]["sha256"], manifest["archive"]["size"])
                    verified = verified and whole_hash(s3, bucket, manifest_key, limit=len(encoded)) == (hashlib.sha256(encoded).hexdigest(), len(encoded))
                    if verified:
                        journal["remote"] = dict(target, delivered_at=time.time())
                        journal.pop("delivery_intent", None)
                        save_check(state, journal, proof=proof)
                        return {"run_id": run_id, "remote_delivered": True, "already_delivered": True}
                except Exception:
                    pass
            with artifacts.open_archive(state, run_id, journal) as artifact:
                # Readback below compares the remote object with this manifest.
                if artifact.manifest != manifest:
                    raise BackupError("archive-changed-during-delivery")
                upload(s3, bucket, archive_key, artifact.reader, journal, state)
            if whole_hash(s3, bucket, archive_key, limit=manifest["archive"]["size"]) != (manifest["archive"]["sha256"], manifest["archive"]["size"]):
                raise BackupError("s3-readback-mismatch")
            s3.put_object(Bucket=bucket, Key=manifest_key, Body=encoded, ContentLength=len(encoded))
            if whole_hash(s3, bucket, manifest_key, limit=len(encoded)) != (hashlib.sha256(encoded).hexdigest(), len(encoded)):
                raise BackupError("s3-manifest-readback-mismatch")
            newer = [item for item in state.journals() if item.get("remote_delivered") and not item.get("retained_deleted")
                     and item["created_at"] > journal["created_at"] and item.get("remote", {}).get("bucket") == bucket
                     and item["remote"].get("manifest_key") == base + item["run_id"] + ".manifest.json"]
            if not newer:
                publish_pointer(state, s3, dict(journal, remote=target))
            journal.update({"remote_delivered": True, "delivery_error": None, "remote": dict(target, delivered_at=time.time())})
            journal.pop("delivery_intent", None)
            journal.pop("remote_pruned", None)
            save_check(state, journal, proof=proof)
            return {"run_id": run_id, "remote_delivered": True}
        except Exception as error:
            journal["delivery_error"] = error.code if isinstance(error, BackupError) else "s3-delivery-failed"
            state.save(journal)
            raise BackupError(journal["delivery_error"]) from None


def destination_credentials_marker(state, envelope):
    """Bind proof to current S3 credentials without persisting a secret or its hash."""
    key = envelope.get('framework', {}).get('app_key')
    credentials = envelope.get('credentials') or {}
    values = [credentials.get(name, '') for name in ('access_key', 'secret_key', 'session_token')]
    if not isinstance(key, str) or not key or not all(isinstance(value, str) for value in values) or not all(values[:2]):
        return None
    payload = json.dumps([state.uuid, *values], separators=(',', ':')).encode()
    return hmac.new(key.encode(), b'backups-destination-credentials-v1\0' + payload, hashlib.sha256).hexdigest()


def destination_test_binding(state, envelope):
    """Build one safe current binding; reuse expensive key validation in overview."""
    if state is None or envelope is None:
        return {}
    try:
        binding = {"destination": envelope["settings"]["destination"],
                   "destination_id": destination_id(state, envelope), "key_status": None}
        if binding["destination"] == "s3":
            binding["credentials_marker"] = destination_credentials_marker(state, envelope)
            binding["format"] = encryption.FORMAT if encryption.enabled(envelope) else remote_artifacts.PLAINTEXT
            if binding["format"] == encryption.FORMAT:
                try:
                    record = encryption.key(envelope, active=True)
                    binding["key_fingerprint"] = record["fingerprint"]["value"]
                    binding["key_status"] = {"code": None}
                except BackupError as error:
                    binding["key_status"] = {"code": error.code}
        return binding
    except (BackupError, KeyError, TypeError, ValueError):
        return {}


def destination_test_matches(result, binding):
    """Whether a passed or failed test used the current provider, credentials, format and key."""
    if (not binding or result.get("destination") != binding["destination"]
            or result.get("destination_id") != binding["destination_id"]):
        return False
    if binding["destination"] == "local":
        return True
    if not binding.get('credentials_marker') or result.get('credentials_marker') != binding['credentials_marker']:
        return False
    if result.get("format", remote_artifacts.PLAINTEXT) != binding["format"]:
        return False
    if binding["format"] == encryption.FORMAT:
        return bool(binding.get("key_fingerprint") and result.get("key_fingerprint") == binding["key_fingerprint"])
    return "key_fingerprint" not in result


def destination_test_current(state, envelope, item, result, destination_binding=None):
    """A test badge proves its current provider, credentials, format and acknowledged key."""
    return (item.get("status") == "complete" and result.get("verified") is True and destination_test_matches(result,
        destination_binding if destination_binding is not None else destination_test_binding(state, envelope)))


def destination_test(state, envelope, envelope_loader=None, locked=False):
    with contextlib.nullcontext() if locked else state.lock():
        if envelope_loader is not None:
            envelope = envelope_loader()
        result = _destination_test(state, envelope)
        if result['destination'] == 's3':
            result['credentials_marker'] = destination_credentials_marker(state, envelope)
        return result


def _destination_test(state, envelope):
    if envelope["settings"]["destination"] == "local":
        from .engine import destination
        try:
            probe = destination(state, envelope) / (".probe-" + uuid.uuid4().hex)
            try:
                atomic_json(probe, {"installation_uuid": state.uuid})
                if read_json(probe)["installation_uuid"] != state.uuid:
                    raise BackupError("destination-probe-failed")
            finally:
                probe.unlink(missing_ok=True)
        except OSError:
            raise BackupError("destination-probe-failed") from None
        return {"destination": "local", "destination_id": destination_id(state, envelope), "verified": True}
    if encryption.enabled(envelope):
        return remote_artifacts.destination_test(state, envelope)
    s3 = client(envelope)
    bucket = envelope["settings"]["s3_bucket"]
    key = prefix(state, envelope) + "probes/" + uuid.uuid4().hex
    payload = os.urandom(1024)
    failure = None
    try:
        s3.put_object(Bucket=bucket, Key=key, Body=payload, ContentLength=len(payload))
        if whole_hash(s3, bucket, key) != (hashlib.sha256(payload).hexdigest(), len(payload)):
            raise BackupError("destination-readback-mismatch")
    except Exception as error:
        failure = error.code if isinstance(error, BackupError) else "destination-test-failed"
    finally:
        try:
            s3.delete_object(Bucket=bucket, Key=key)
        except Exception:
            failure = failure or "destination-probe-cleanup-failed"
    if failure:
        raise BackupError(failure)
    return {"destination": "s3", "destination_id": destination_id(state, envelope), "verified": True, "format": remote_artifacts.PLAINTEXT}


def pointer_bytes(state, item):
    remote = item["remote"]
    value = {"installation_uuid": state.uuid, "run_id": item["run_id"], "manifest_key": remote["manifest_key"]}
    if remote_artifacts.format_of(remote) == encryption.FORMAT:
        value.update(format=encryption.FORMAT, descriptor_sha256=remote["descriptor_digest"]["sha256"])
        return remote_artifacts.encode(value)
    return json.dumps(value).encode()


def publish_pointer(state, s3, item):
    """Read, compare and verify discovery metadata under the caller's run lock."""
    remote = item['remote']
    bucket = remote['bucket']
    key = remote['scope']['prefix'] + 'lastmanifest.json'
    try:
        body = s3.get_object(Bucket=bucket, Key=key)['Body']
    except Exception as error:
        if not absent(error):
            raise
    else:
        try:
            data = body.read(65537)
        finally:
            body.close()
        try:
            if len(data) > 65536:
                raise ValueError()
            current = json.loads(data)
            if current['installation_uuid'] != state.uuid:
                raise ValueError()
            previous = artifacts.journal(state, current['run_id'])
            previous_remote = previous.get('remote') or previous.get('delivery_intent') or {}
            if (previous_remote.get('scope') != remote['scope']
                    or current['manifest_key'] != previous_remote.get('manifest_key')):
                raise ValueError()
            gone = ((previous.get('remote_observation') or {}).get('status') in ('missing', 'damaged', 'none')
                    or previous.get('remote_delete_intent') or previous.get('remote_pruned')
                    or previous.get('retained_deleted'))
            if previous['created_at'] > item['created_at'] and not gone:
                return
        except (BackupError, KeyError, TypeError, ValueError, OSError):
            raise BackupError('s3-pointer-invalid') from None
    value = pointer_bytes(state, item)
    s3.put_object(Bucket=bucket, Key=key, Body=value, ContentLength=len(value))
    if whole_hash(s3, bucket, key, limit=len(value)) != (hashlib.sha256(value).hexdigest(), len(value)):
        raise BackupError('s3-pointer-readback-mismatch')


def hash_or_missing(s3, bucket, key, limit=None):
    try:
        return whole_hash(s3, bucket, key, limit=limit)
    except Exception as error:
        if absent(error):
            return None
        raise
