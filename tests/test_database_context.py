"""The database password reaches the bridge and the settings writer only through their private context, never in output,
errors, arguments or an inherited environment."""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from paymenter_backups import cli
from paymenter_backups.native_writer import run


MARIADB_CONTEXT = {
    "schema_version": 1,
    "default": "mariadb",
    "connection": {
        "driver": "mariadb",
        "host": "127.0.0.1",
        "port": "3307",
        "unix_socket": "",
        "database": "paymenter_fixture",
        "username": "fixture",
        "password": "fixture-password",
        "prefix": "",
        "options": {},
        "charset": "utf8mb4",
        "collation": "utf8mb4_unicode_ci",
        "strict": True,
        "engine": None,
        "prefix_indexes": True,
    },
}


class DatabaseContextTests(unittest.TestCase):
    def test_native_writer_cause_redacts_connection_secrets(self):
        cause = cli.native_writer_cause(
            b"PDO error for fixture: password=fixture-password username=fixture-user",
        )
        self.assertNotIn("fixture-password", cause)
        self.assertNotIn("fixture-user", cause)
        self.assertEqual(cause, "unrecognized")

    def test_bridge_wraps_context_and_payload_on_private_stdin(self):
        from paymenter_backups import config as config_module
        from paymenter_backups.cli import parser

        args = parser().parse_args([
            "--app", "/fixture/app", "--private-root", "/fixture/private",
            "--bridge", "/fixture/bridge.php", "--php", "/usr/bin/php", "config", "check",
        ])
        args.database_connection = MARIADB_CONTEXT
        expected_payload = {"access_key": "fixture-key"}
        completed = SimpleNamespace(returncode=0, stdout=b"{}", stderr=b"")
        with patch("subprocess.run", return_value=completed) as run:
            self.assertEqual(config_module.bridge(args, "credentials-check", expected_payload), {})

        command = run.call_args.args[0]
        self.assertIn("--database-connection-stdin", command)
        sent = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(sent, {
            "database_connection": MARIADB_CONTEXT,
            "payload": expected_payload,
        })
        self.assertNotIn("fixture-password", json.dumps(command))

    def test_artisan_child_gets_only_validated_database_environment(self):
        # This child models Artisan's environment lookup before the command can
        # read its JSON stdin. Its parent has DB settings and unrelated secrets,
        # but native_writer must send only the resolved MariaDB allowlist.
        script = (
            "import json, os, sys; "
            "keys = ('DB_CONNECTION','DB_URL','DB_HOST','DB_PORT','DB_DATABASE',"
            "'DB_USERNAME','DB_PASSWORD','DB_SOCKET','DB_PREFIX','DB_CHARSET',"
            "'DB_COLLATION','DB_STRICT','DB_ENGINE','DB_PREFIX_INDEXES'); "
            "print(json.dumps({'environment': {key: os.environ.get(key) for key in keys}, "
            "'unexpected': [key for key in os.environ if key.startswith('DB_') and key not in keys] "
            "or [key for key in ('AWS_SECRET_ACCESS_KEY','MYSQL_PWD','PARENT_CANARY') if key in os.environ], "
            "'stdin': sys.stdin.buffer.read().decode()}))"
        )
        parent_environment = {
            "DB_CONNECTION": "sqlite",
            "DB_DATABASE": "must-not-leak",
            "DB_PASSWORD": "parent-secret",
            "AWS_SECRET_ACCESS_KEY": "aws-secret",
            "MYSQL_PWD": "mysql-secret",
            "PARENT_CANARY": "parent-canary",
        }
        payload = b'{"settings":{"dump":"/usr/bin/mariadb-dump"}}'
        with tempfile.TemporaryDirectory(prefix="backups-writer-db-context-") as temporary:
            script_path = pathlib.Path(temporary) / "artisan-child.py"
            script_path.write_text(script)
            command = [sys.executable, str(script_path)]
            with patch.dict(os.environ, parent_environment, clear=True):
                result = run(command, payload, (), database_context=MARIADB_CONTEXT)

        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        observed = json.loads(result.stdout)
        self.assertEqual(observed["environment"], {
            "DB_CONNECTION": "mariadb",
            "DB_URL": "null",
            "DB_HOST": "127.0.0.1",
            "DB_PORT": "3307",
            "DB_DATABASE": "paymenter_fixture",
            "DB_USERNAME": "fixture",
            "DB_PASSWORD": "fixture-password",
            "DB_SOCKET": "",
            "DB_PREFIX": "",
            "DB_CHARSET": "utf8mb4",
            "DB_COLLATION": "utf8mb4_unicode_ci",
            "DB_STRICT": "true",
            "DB_ENGINE": "null",
            "DB_PREFIX_INDEXES": "true",
        })
        self.assertEqual(observed["unexpected"], [])
        self.assertEqual(observed["stdin"], payload.decode())
        self.assertNotIn("fixture-password", " ".join(command))


ROOT = pathlib.Path(__file__).resolve().parents[1]
PHP = os.environ.get("PAYMENTER_BACKUPS_TEST_PHP") or shutil.which("php")
BRIDGE = ROOT / "extension/Backups/bridge.php"
SAFE_ENVIRONMENT = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "LANG": "C.UTF-8",
    "LC_ALL": "C.UTF-8",
    "TZ": "UTC",
}


@unittest.skipUnless(PHP, "PHP CLI required for bridge integration")
class RealBridgeDatabaseContextTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="backups-real-bridge-")
        self.addCleanup(self.temporary.cleanup)
        self.base = pathlib.Path(self.temporary.name)
        self.app = self.base / "app"
        (self.app / "vendor").mkdir(parents=True)
        self.private = self.base / "paymenter-backups-private"
        self.private.mkdir(mode=0o700)
        # Keep the Laravel bootstrap small while executing bridge.php itself.
        # These framework boundary classes let the production bridge reach its
        # PDO-driver check without needing a full Paymenter checkout.
        (self.app / "vendor/autoload.php").write_text(r'''<?php
namespace Illuminate\Foundation {
    final class Application {
        public function __construct(string $base) {}
        public function bootstrapWith(array $bootstrappers): void {}
        public function make(string $name): object { return new \FixtureConfig(); }
    }
}
namespace Illuminate\Foundation\Bootstrap {
    final class LoadConfiguration {}
    final class LoadEnvironmentVariables {}
}
namespace {
    final class FixtureConfig {
        public function get(string $key, mixed $default = null): mixed { return $default; }
        public function set(string $key, mixed $value): void {}
    }
}
''')
        drivers = subprocess.run(
            [PHP, "-r", "echo json_encode(PDO::getAvailableDrivers());"],
            capture_output=True, check=True, timeout=10, env=SAFE_ENVIRONMENT,
        )
        self.drivers = json.loads(drivers.stdout)
        self.expected_bridge_error = (
            "database-pdo-driver-unavailable"
            if "mysql" not in self.drivers else "database-connection-failed"
        )

    def bridge_call(self, verb):
        request = {"database_connection": MARIADB_CONTEXT, "payload": None}
        return subprocess.run(
            [PHP, str(BRIDGE), verb, "--app", str(self.app), "--private-root", str(self.private),
             "--database-connection-stdin"],
            input=json.dumps(request).encode(), capture_output=True, timeout=15,
            env=SAFE_ENVIRONMENT,
        )

    def test_real_bridge_accepts_mariadb_context_for_read_and_read_settings(self):
        for verb in ("read", "read-settings"):
            with self.subTest(verb=verb):
                result = self.bridge_call(verb)
                self.assertEqual(result.returncode, 1, result.stdout.decode(errors="replace"))
                self.assertEqual(json.loads(result.stderr), {"error": self.expected_bridge_error})


if __name__ == "__main__":
    unittest.main()
