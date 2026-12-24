"""PHP private-data path and administrator diagnostics."""
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PHP = os.environ.get("PAYMENTER_BACKUPS_TEST_PHP") or shutil.which("php")


@unittest.skipUnless(PHP, "PHP required")
class PrivateStoreUiTests(unittest.TestCase):
    # The advice each problem gets, by the details that choose it. Tests compare the choice, never its words.
    ADVICE = {
        "check-saved": ("private-root-invalid", {"repair_required": True, "identified": False}),
        "new-folder": ("private-root-invalid", {"reason": "mode", "identified": False}),
        "owner": ("private-root-invalid", {"reason": "owner", "identified": True}),
        "mode": ("private-root-invalid", {"reason": "mode", "identified": True}),
        "restore-access": ("private-root-unavailable", {"repair_required": True, "identified": True}),
    }

    def format(self, code, **params):
        return self.php(
            'require $argv[1]; echo Paymenter\\Extensions\\Others\\Backups\\Messages\\Codes::privateRootProblem('
            'json_decode($argv[2], true, 16, JSON_THROW_ON_ERROR));',
            ROOT / "extension/Backups/Messages/Codes.php", json.dumps({"code": code, "params": params}),
        )

    def advice(self, kind, path):
        code, params = self.ADVICE[kind]
        return self.format(code, path=str(path), **params)

    def test_private_root_guidance_matches_saved_and_identified_state(self):
        path = "/private/backups"
        advice = {kind: self.advice(kind, path) for kind in self.ADVICE}
        self.assertEqual(len(set(advice.values())), len(advice))
        self.assertTrue(all(path in message for message in advice.values()))
        for code, reason, repair in (("private-root-invalid", "owner", "owner"), ("private-root-invalid", "mode", "mode"),
                                     ("private-root-unavailable", None, "restore-access")):
            for saved, identified, expected in ((True, False, "check-saved"), (True, True, repair), (False, False, "new-folder")):
                with self.subTest(code=code, reason=reason, saved=saved, identified=identified):
                    message = self.format(code, path=path, reason=reason, repair_required=saved, identified=identified, path_exists=True)
                    self.assertEqual(message, advice[expected])

    def test_pinned_unmarked_root_has_conditional_repair_guidance(self):
        with tempfile.TemporaryDirectory(prefix="backups-pinned-unmarked-") as temporary:
            base = pathlib.Path(temporary)
            app = base / "app"
            app.mkdir()
            private = base / "private"
            private.mkdir(mode=0o755)
            private.chmod(0o755)
            for action in ("inspect", "save"):
                with self.subTest(action=action):
                    result = self.page_guidance(app, str(private), action, local_byte_budget=123)
                    self.assertTrue(result["problem"]["params"]["repair_required"])
                    self.assertFalse(result["problem"]["params"]["identified"])
                    self.assertEqual(result["message"], self.advice("check-saved", private))
                    if action == "save":
                        self.assertEqual(result["errors"]["settings.private_root"], result["message"])
            self.assertEqual(list(private.iterdir()), [])

    def page_guidance(self, app, configured="", action="inspect", failure="", **changes):
        result = subprocess.run(
            [PHP, str(ROOT / "tests/integration/private_root_guidance.php")],
            input=json.dumps({"app": str(app), "configured": configured, "action": action,
                              "failure": failure, "changes": changes}),
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    @unittest.skipIf(os.geteuid() == 0, "Search permissions require a non-root account")
    def test_saved_default_without_search_permission_keeps_page_repair_guidance(self):
        with tempfile.TemporaryDirectory(prefix="backups-default-guidance-") as temporary:
            base = pathlib.Path(temporary)
            app = base / "app"
            app.mkdir()
            private = base / "paymenter-backups-private"
            private.mkdir(mode=0o700)
            marker = private / "installation.json"
            marker.write_text('{"installation_uuid":"fixture"}')
            private.chmod(0o000)
            try:
                result = self.page_guidance(app)
            finally:
                private.chmod(0o700)
            self.assertTrue(result["initialized"])
            self.assertEqual(result["overview"]["configuration"]["error"], "private-root-invalid")
            self.assertTrue(result["problem"]["params"].get("repair_required"))
            self.assertFalse(result["problem"]["params"]["identified"])
            self.assertEqual(result["message"], self.advice("check-saved", private))
            self.assertEqual(marker.read_text(), '{"installation_uuid":"fixture"}')

    @unittest.skipIf(os.geteuid() == 0, "Search permissions require a non-root account")
    def test_save_repairs_inaccessible_saved_default_and_refuses_a_move(self):
        with tempfile.TemporaryDirectory(prefix="backups-default-save-") as temporary:
            base = pathlib.Path(temporary)
            app = base / "app"
            app.mkdir()
            private = base / "paymenter-backups-private"
            private.mkdir(mode=0o700)
            marker = private / "installation.json"
            marker.write_text('{"installation_uuid":"fixture"}')
            private.chmod(0o000)
            try:
                for configured in ("", str(private)):
                    with self.subTest(configured=configured):
                        result = self.page_guidance(app, configured, "save", local_byte_budget=123)
                        message = result["errors"]["settings.private_root"]
                        self.assertEqual(message, self.advice("check-saved", private))
                replacement = base / "replacement"
                result = self.page_guidance(app, action="save", private_root=str(replacement))
                self.assertIn("can't be changed after setup", result["errors"]["settings.private_root"])
                self.assertFalse(replacement.exists())
            finally:
                private.chmod(0o700)
            self.assertEqual(marker.read_text(), '{"installation_uuid":"fixture"}')

    @unittest.skipIf(os.geteuid() == 0, "Search permissions require a non-root account")
    def test_save_errors_keep_default_root_repair_guidance(self):
        with tempfile.TemporaryDirectory(prefix="backups-default-save-error-") as temporary:
            base = pathlib.Path(temporary)
            app = base / "app"
            app.mkdir()
            private = base / "paymenter-backups-private"
            private.mkdir(mode=0o700)
            marker = private / "installation.json"
            marker.write_text('{"installation_uuid":"fixture"}')
            for failure in ("throw", "incomplete"):
                with self.subTest(failure=failure):
                    try:
                        result = self.page_guidance(app, action="save", failure=failure, local_byte_budget=123)
                        self.assertEqual(private.stat().st_mode & 0o777, 0)
                        self.assertEqual(result["errors"]["settings.private_root"], self.advice("check-saved", private))
                    finally:
                        private.chmod(0o700)
            self.assertEqual(marker.read_text(), '{"installation_uuid":"fixture"}')

    def test_readable_unsaved_default_keeps_new_folder_guidance(self):
        with tempfile.TemporaryDirectory(prefix="backups-default-unsaved-") as temporary:
            base = pathlib.Path(temporary)
            app = base / "app"
            app.mkdir()
            private = base / "paymenter-backups-private"
            first = self.page_guidance(app)
            self.assertIsNone(first["problem"])
            # Before its engine call the page finds the extension's row once and reads its settings once.
            self.assertEqual(first["overview_queries"], 2)
            self.assertFalse(private.exists())
            private.mkdir(mode=0o755)
            private.chmod(0o755)
            for action in ("inspect", "save"):
                with self.subTest(action=action):
                    result = self.page_guidance(app, action=action, local_byte_budget=123)
                    self.assertNotIn("repair_required", result["problem"]["params"])
                    self.assertEqual(result["message"], self.advice("new-folder", private))
                    if action == "save":
                        self.assertEqual(result["errors"]["settings.private_root"], result["message"])
            self.assertEqual(list(private.iterdir()), [])

    @unittest.skipIf(os.geteuid() == 0, "Search permissions require a non-root account")
    def test_proposed_inaccessible_unsaved_directory_keeps_new_folder_guidance(self):
        with tempfile.TemporaryDirectory(prefix="backups-proposed-unsaved-") as temporary:
            base = pathlib.Path(temporary)
            app = base / "app"
            app.mkdir()
            private = base / "proposed"
            private.mkdir(mode=0o700)
            private.chmod(0o000)
            try:
                result = self.page_guidance(app, action="save", private_root=str(private))
                message = result["errors"]["settings.private_root"]
                self.assertEqual(message, self.advice("new-folder", private))
            finally:
                private.chmod(0o700)
            self.assertEqual(list(private.iterdir()), [])

    @unittest.skipIf(os.geteuid() == 0, "Search permissions require a non-root account")
    def test_inaccessible_legacy_default_with_unknown_identity_requires_repair(self):
        with tempfile.TemporaryDirectory(prefix="backups-default-ambiguous-") as temporary:
            base = pathlib.Path(temporary)
            app = base / "app"
            app.mkdir()
            private = base / "paymenter-backups-private"
            private.mkdir(mode=0o700)
            private.chmod(0o000)
            try:
                result = self.page_guidance(app)
                self.assertTrue(result["problem"]["params"].get("repair_required"))
                self.assertEqual(result["message"], self.advice("check-saved", private))
            finally:
                private.chmod(0o700)
            self.assertEqual(list(private.iterdir()), [])

    def php(self, program, *arguments):
        program = ('if (!function_exists("posix_geteuid")) { function posix_geteuid() { return getmyuid(); } } '
                   + program)
        result = subprocess.run(
            [PHP, "-r", program, *map(str, arguments)],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def private_root_problem(self, app, private, setup="", saved_root=False):
        source = ROOT / "extension/Backups/PrivateStore.php"
        messages = ROOT / "extension/Backups/Messages/Codes.php"
        result = self.php(
            setup
            + 'require $argv[1]; require $argv[4]; $problem = '
            + 'Paymenter\\Extensions\\Others\\Backups\\PrivateStore::problem($argv[2], $argv[3], [], $argv[5] === "true"); '
            + 'echo json_encode(["problem" => $problem, "message" => '
            + 'Paymenter\\Extensions\\Others\\Backups\\Messages\\Codes::privateRootProblem($problem)], JSON_THROW_ON_ERROR);',
            source, app, private, messages, "true" if saved_root else "false",
        )
        return json.loads(result)

    def test_paymenter_at_filesystem_root_gets_a_single_slash_default(self):
        source = ROOT / "extension/Backups/PrivateStore.php"
        path = self.php(
            'require $argv[1]; echo Paymenter\\Extensions\\Others\\Backups\\PrivateStore::root("/app");',
            source,
        )
        self.assertEqual(path, "/paymenter-backups-private")

    def test_owner_problem_is_formatted_with_a_bounded_sanitized_path(self):
        source = ROOT / "extension/Backups/Messages/Codes.php"
        message = self.php(
            'require $argv[1]; echo '
            'Paymenter\\Extensions\\Others\\Backups\\Messages\\Codes::privateRootProblem('
            '["code" => "private-root-invalid", "params" => ["path" => "/private/" . str_repeat("x", 500) . "\\n", "reason" => "owner", "identified" => true]]);',
            source,
        )
        self.assertNotIn("\n", message)
        self.assertLess(len(message), 700)

    def test_generic_private_store_errors_do_not_recommend_changing_shared_folders(self):
        source = ROOT / "extension/Backups/Messages/Codes.php"
        output = self.php(
            'require $argv[1]; $codes = ["private-root-invalid", "private-root-unavailable", "owner-mismatch", '
            '"private-state-permissions", "private-file-invalid"]; $messages = []; '
            'foreach ($codes as $code) { $messages[$code] = '
            'Paymenter\\Extensions\\Others\\Backups\\Messages\\Codes::error($code); } '
            'echo json_encode($messages, JSON_THROW_ON_ERROR);',
            source,
        )
        messages = json.loads(output)
        for message in messages.values():
            self.assertNotIn("chmod", message.lower())
            self.assertNotIn("change its owner", message.lower())
            self.assertNotIn("set its mode", message.lower())
            self.assertNotIn("permissions to 700", message.lower())
        for code in ("private-root-invalid", "private-root-unavailable", "owner-mismatch"):
            self.assertIn("new, dedicated, empty folder", messages[code])

    def test_unwritable_parent_returns_an_actionable_data_directory_line(self):
        with tempfile.TemporaryDirectory(prefix="backups-private-store-") as temporary:
            base = pathlib.Path(temporary)
            app = base / "app"
            (app / "public").mkdir(parents=True)
            parent = base / "read-only"
            parent.mkdir(mode=0o700)
            parent.chmod(0o500)
            path = parent / "paymenter-backups-private"
            source = ROOT / "extension/Backups/PrivateStore.php"
            try:
                result = json.loads(self.php(
                    'require $argv[1]; require $argv[4]; $problem = '
                    'Paymenter\\Extensions\\Others\\Backups\\PrivateStore::problem($argv[2], $argv[3]); '
                    '$formatted = Paymenter\\Extensions\\Others\\Backups\\Messages\\Codes::privateRootProblem('
                    '["code" => "private-root-unavailable", "params" => ["path" => $argv[3], '
                    '"parent" => dirname($argv[3]), "parent_is_folder" => true]]); '
                    'echo json_encode(["problem" => $problem, "parent_writable" => is_writable(dirname($argv[3])), '
                    '"formatted" => $formatted], '
                    'JSON_THROW_ON_ERROR);',
                    source, app, path, ROOT / "extension/Backups/Messages/Codes.php",
                ))
            finally:
                parent.chmod(0o700)
            self.assertIn(str(path), result["formatted"])
            self.assertIn(str(parent), result["formatted"])
            if result["parent_writable"]:
                self.assertIsNone(result["problem"], "PHP can write to the parent, so the path is not unavailable")
            else:
                self.assertEqual(result["problem"]["code"], "private-root-unavailable")
                self.assertEqual(result["problem"]["params"], {
                    "path": str(path), "parent": str(parent), "parent_is_folder": True,
                    "path_exists": False, "identified": False,
                })
                self.assertNotIn("message", result["problem"])

    def test_read_only_parent_check_handles_root_write_semantics(self):
        with tempfile.TemporaryDirectory(prefix="backups-private-store-root-") as temporary:
            base = pathlib.Path(temporary)
            app = base / "app"
            (app / "public").mkdir(parents=True)
            parent = base / "read-only"
            parent.mkdir(mode=0o700)
            parent.chmod(0o500)
            path = parent / "paymenter-backups-private"
            source = ROOT / "extension/Backups/PrivateStore.php"
            result = json.loads(self.php(
                'eval("namespace Paymenter\\\\Extensions\\\\Others\\\\Backups; '
                'function is_writable(\\$path) { return true; }"); '
                'require $argv[1]; $problem = '
                'Paymenter\\Extensions\\Others\\Backups\\PrivateStore::problem($argv[2], $argv[3]); '
                'echo json_encode(["problem" => $problem], JSON_THROW_ON_ERROR);',
                source, app, path,
            ))
            parent.chmod(0o700)
            self.assertIsNone(result["problem"])

    def test_existing_private_directory_wrong_mode_has_a_specific_fix(self):
        with tempfile.TemporaryDirectory(prefix="backups-private-store-mode-") as temporary:
            base = pathlib.Path(temporary)
            app = base / "app"
            (app / "public").mkdir(parents=True)
            private = base / "private"
            private.mkdir(mode=0o700)
            (private / "installation.json").write_text('{"schema_version":1}')
            private.chmod(0o750)
            source = ROOT / "extension/Backups/PrivateStore.php"
            result = json.loads(self.php(
                'require $argv[1]; require $argv[4]; $problem = '
                'Paymenter\\Extensions\\Others\\Backups\\PrivateStore::problem($argv[2], $argv[3]); '
                'echo json_encode(["problem" => $problem, "message" => '
                'Paymenter\\Extensions\\Others\\Backups\\Messages\\Codes::privateRootProblem($problem)], '
                'JSON_THROW_ON_ERROR);',
                source, app, private, ROOT / "extension/Backups/Messages/Codes.php",
            ))
            self.assertEqual(result["problem"]["code"], "private-root-invalid")
            self.assertEqual(result["problem"]["params"], {"path": str(private), "reason": "mode", "identified": True})
            self.assertNotIn("message", result["problem"])
            self.assertEqual(result["message"], self.advice("mode", private))
            code = self.php(
                'require $argv[1]; try { Paymenter\\Extensions\\Others\\Backups\\PrivateStore::root($argv[2], $argv[3]); } '
                'catch (RuntimeException $error) { echo $error->getMessage(); }',
                source, app, private,
            )
            self.assertEqual(code, "private-root-invalid")

    def test_unidentified_foreign_filesystem_root_prompts_for_a_new_dedicated_folder(self):
        with tempfile.TemporaryDirectory(prefix="backups-private-store-foreign-") as temporary:
            base = pathlib.Path(temporary)
            app = base / "app"
            (app / "public").mkdir(parents=True)
            private = pathlib.Path("/")
            setup = (
                'eval("namespace Paymenter\\\\Extensions\\\\Others\\\\Backups; '
                'function posix_geteuid() { return 999999; }"); '
            )
            result = self.private_root_problem(app, private, setup)
            self.assertEqual(result["problem"]["code"], "private-root-invalid")
            self.assertEqual(result["problem"]["params"]["path"], "/")
            self.assertEqual(result["problem"]["params"]["reason"], "owner")
            self.assertEqual(result["message"], self.advice("new-folder", private))

    def test_unidentified_0755_directory_prompts_for_a_new_dedicated_folder(self):
        with tempfile.TemporaryDirectory(prefix="backups-private-store-shared-") as temporary:
            base = pathlib.Path(temporary)
            app = base / "app"
            (app / "public").mkdir(parents=True)
            private = base / "shared"
            private.mkdir(mode=0o755)
            private.chmod(0o755)
            result = self.private_root_problem(app, private)
            self.assertEqual(result["problem"]["code"], "private-root-invalid")
            self.assertEqual(result["problem"]["params"]["reason"], "mode")
            self.assertNotIn("repair_required", result["problem"]["params"])
            self.assertEqual(result["message"], self.advice("new-folder", private))

    def test_identified_directory_with_wrong_mode_keeps_repair_instructions(self):
        with tempfile.TemporaryDirectory(prefix="backups-private-store-identified-") as temporary:
            base = pathlib.Path(temporary)
            app = base / "app"
            (app / "public").mkdir(parents=True)
            private = base / "private"
            private.mkdir(mode=0o750)
            (private / "installation.json").write_text('{"schema_version":1}')
            private.chmod(0o750)
            result = self.private_root_problem(app, private)
            self.assertEqual(result["problem"]["params"]["reason"], "mode")
            self.assertEqual(result["message"], self.advice("mode", private))

    def test_unreadable_installation_marker_does_not_identify_directory_for_repair(self):
        with tempfile.TemporaryDirectory(prefix="backups-private-store-marker-") as temporary:
            base = pathlib.Path(temporary)
            app = base / "app"
            (app / "public").mkdir(parents=True)
            private = base / "private"
            private.mkdir(mode=0o750)
            private.chmod(0o750)
            marker = private / "installation.json"
            marker.write_text('{"schema_version":1}')
            marker.chmod(0o000)
            setup = (
                'eval("namespace Paymenter\\\\Extensions\\\\Others\\\\Backups; '
                'function is_readable(\\$path) { return !str_ends_with(\\$path, \'/installation.json\'); }"); '
            )
            try:
                result = self.private_root_problem(app, private, setup)
            finally:
                marker.chmod(0o600)
            self.assertEqual(result["problem"]["params"]["reason"], "mode")
            self.assertNotIn("repair_required", result["problem"]["params"])
            self.assertEqual(result["message"], self.advice("new-folder", private))

    def test_saved_root_with_unreadable_installation_marker_keeps_repair_guidance(self):
        with tempfile.TemporaryDirectory(prefix="backups-private-store-saved-marker-") as temporary:
            base = pathlib.Path(temporary)
            app = base / "app"
            (app / "public").mkdir(parents=True)
            private = base / "private"
            private.mkdir(mode=0o750)
            marker = private / "installation.json"
            marker.write_text('{"schema_version":1}')
            marker.chmod(0o000)
            private.chmod(0o750)
            setup = (
                'eval("namespace Paymenter\\\\Extensions\\\\Others\\\\Backups; '
                'function is_readable(\\$path) { return !str_ends_with(\\$path, \'/installation.json\'); }"); '
            )
            try:
                result = self.private_root_problem(app, private, setup, saved_root=True)
            finally:
                marker.chmod(0o600)
            self.assertEqual(result["problem"]["code"], "private-root-invalid")
            self.assertFalse(result["problem"]["params"]["identified"])
            self.assertTrue(result["problem"]["params"]["repair_required"])
            self.assertEqual(result["message"], self.advice("check-saved", private))

    def test_saved_unavailable_root_with_unreadable_marker_keeps_repair_guidance(self):
        with tempfile.TemporaryDirectory(prefix="backups-private-store-saved-unavailable-") as temporary:
            base = pathlib.Path(temporary)
            app = base / "app"
            (app / "public").mkdir(parents=True)
            private = base / "private"
            private.mkdir(mode=0o750)
            marker = private / "installation.json"
            marker.write_text('{"schema_version":1}')
            marker.chmod(0o000)
            private.chmod(0o750)
            setup = (
                'eval("namespace Paymenter\\\\Extensions\\\\Others\\\\Backups; '
                'function is_readable(\\$path) { return !str_ends_with(\\$path, \'/installation.json\'); } '
                'function is_dir(\\$path) { return !str_ends_with(\\$path, \'/private\'); }"); '
            )
            try:
                result = self.private_root_problem(app, private, setup, saved_root=True)
            finally:
                marker.chmod(0o600)
            self.assertEqual(result["problem"]["code"], "private-root-unavailable")
            self.assertTrue(result["problem"]["params"]["path_exists"])
            self.assertFalse(result["problem"]["params"]["identified"])
            self.assertTrue(result["problem"]["params"]["repair_required"])
            self.assertEqual(result["message"], self.advice("check-saved", private))

    def test_unreadable_unidentified_directory_prompts_for_a_new_folder(self):
        with tempfile.TemporaryDirectory(prefix="backups-private-store-unreadable-") as temporary:
            base = pathlib.Path(temporary)
            app = base / "app"
            (app / "public").mkdir(parents=True)
            private = base / "shared"
            private.mkdir(mode=0o700)
            private.chmod(0o000)
            try:
                result = self.private_root_problem(app, private)
            finally:
                private.chmod(0o700)
            self.assertEqual(result["message"], self.advice("new-folder", private))

    def test_existing_unusable_data_directory_stays_in_repair_mode(self):
        with tempfile.TemporaryDirectory(prefix="backups-private-store-repair-") as temporary:
            base = pathlib.Path(temporary)
            app = base / "app"
            app.mkdir()
            private = base / "private"
            private.mkdir(mode=0o700)
            (private / "installation.json").write_text('{"installation_uuid":"fixture"}')
            private.chmod(0o000)
            source = ROOT / "extension/Backups/PrivateStore.php"
            try:
                result = json.loads(self.php(
                    'require $argv[1]; $protected = '
                    'Paymenter\\Extensions\\Others\\Backups\\PrivateStore::installedOrRequiresRepair($argv[3]); '
                    '$rootCode = "none"; try { Paymenter\\Extensions\\Others\\Backups\\PrivateStore::root($argv[2], $argv[3]); } '
                    'catch (RuntimeException $error) { $rootCode = $error->getMessage(); } '
                    'echo json_encode(["protected" => $protected, "root_code" => $rootCode], JSON_THROW_ON_ERROR);',
                    source, app, private,
                ))
            finally:
                private.chmod(0o700)
            self.assertEqual(result, {"protected": True, "root_code": "private-root-invalid"})

    def test_existing_unreadable_root_stays_in_repair_state(self):
        with tempfile.TemporaryDirectory(prefix="backups-private-store-repair-") as temporary:
            base = pathlib.Path(temporary)
            app = base / "app"
            (app / "public").mkdir(parents=True)
            private = base / "private"
            private.mkdir(mode=0o700)
            (private / "installation.json").write_text('{"installation_uuid":"fixture"}')
            empty = base / "empty"
            empty.mkdir(mode=0o700)
            private.chmod(0o000)
            try:
                source = ROOT / "extension/Backups/PrivateStore.php"
                result = json.loads(self.php(
                    'require $argv[1]; echo json_encode(['
                    'Paymenter\\Extensions\\Others\\Backups\\PrivateStore::installedOrRequiresRepair($argv[2]), '
                    'Paymenter\\Extensions\\Others\\Backups\\PrivateStore::installedOrRequiresRepair($argv[3])'
                    '], JSON_THROW_ON_ERROR);',
                    source, private, empty,
                ))
            finally:
                private.chmod(0o700)
            self.assertEqual(result, [True, False])

    def test_unreadable_installation_marker_still_identifies_a_saved_default_root(self):
        with tempfile.TemporaryDirectory(prefix="backups-private-store-saved-default-") as temporary:
            private = pathlib.Path(temporary) / "private"
            private.mkdir(mode=0o700)
            marker = private / "installation.json"
            marker.write_text('{"installation_uuid":"fixture"}')
            marker.chmod(0o000)
            try:
                source = ROOT / "extension/Backups/PrivateStore.php"
                result = self.php(
                    'require $argv[1]; echo json_encode('
                    'Paymenter\\Extensions\\Others\\Backups\\PrivateStore::hasInstallationMarker($argv[2]), '
                    'JSON_THROW_ON_ERROR);',
                    source, private,
                )
            finally:
                marker.chmod(0o600)
            self.assertEqual(json.loads(result), True)


if __name__ == "__main__":
    unittest.main()
