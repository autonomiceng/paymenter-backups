"""A backup runs only while scheduled jobs, queue workers and the billing run are held off, and the site stays up. After a
failed or stopped backup the site leaves maintenance, the failure stays on record, only its own partial archive goes and
a marker someone replaced stays."""
import fcntl
import json
import os
import pathlib
import select
import shlex
import signal
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from paymenter_backups import engine
from paymenter_backups.common import BackupError, atomic_json
from paymenter_backups.engine import capture, verify
from paymenter_backups.maintenance import MARKERS, billing_admission, cleanup, recover
from paymenter_backups.requests import create

from capture_fixture import EMPTY_SYSTEMCTL, Fixture, fixed_reply


class JobCoordinationTests(Fixture):
    def test_full_stays_online_uses_one_dump_and_requires_job_locks(self):
        # Real dump/tar children inspect HTTP availability and the held lock.
        self.serve()
        dump = pathlib.Path(self.envelope["tools"]["dump"])
        count = self.base / "dump-count"
        dump.write_text(dump.read_text() + f"\nimport fcntl,pathlib,urllib.request\n"
                        f"assert urllib.request.urlopen({self.envelope['framework']['app_url']!r}).status == 200\n"
                        f"with open({self.settings['job_lock_paths'][0]!r},'rb') as lock:\n"
                        "    try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)\n"
                        "    except BlockingIOError: pass\n"
                        "    else: raise AssertionError('backup lost its job lock')\n"
                        f"with open({str(count)!r},'a') as stream: stream.write('dump\\n')\n")
        # The maintenance driver is no capture prerequisite.
        self.envelope["framework"]["maintenance_driver"] = "cache"
        journal = capture(self.state, self.envelope)
        self.assertTrue(journal["local_complete"])
        self.assertEqual(count.read_text(), "dump\n")
        self.settings["job_lock_paths"] = []
        self.envelope["tools"]["crontab"] = fixed_reply(self.base / "no-lock", f"* * * * * /usr/bin/php {self.app}/artisan schedule:run")
        with self.assertRaisesRegex(BackupError, "job-uncoordinated"):
            capture(self.state, self.envelope)
        self.assertEqual(count.read_text(), "dump\n")

    def test_full_backup_asks_a_bounded_queue_worker_to_finish(self):
        scheduler = pathlib.Path(self.settings["job_lock_paths"][0])
        queue = self.base / "queue.lock"
        queue.touch(mode=0o600)
        self.settings["job_lock_paths"] = [str(scheduler), str(queue)]
        cron = (f"* * * * * /usr/bin/flock {scheduler} /usr/bin/php {self.app}/artisan schedule:run\n"
                f"* * * * * /usr/bin/flock {queue} /usr/bin/php {self.app}/artisan queue:work --max-time=50")
        self.envelope["tools"]["crontab"] = fixed_reply(self.base / "crontab", cron)
        finished, polled = self.base / "job-finished", self.base / "polled"
        # The command line of a real worker: a program named php runs the application's artisan file.
        (self.base / "worker").mkdir()
        php = self.base / "worker/php"
        php.symlink_to(sys.executable)
        # In the middle of a job. Asked to finish, the job runs on for a few polls. "late" listens only once the backup has polled.
        # Until it listens it is like PHP without pcntl, which catches SIGTERM and exits at once.
        (self.app / "artisan").write_text("""import os,pathlib,signal,time
asked, listens, polled = [], os.environ['LISTENS'], pathlib.Path(os.environ['POLLED'])
signal.signal(signal.SIGTERM, lambda *_: os._exit(143))
def listen():
    signal.signal(signal.SIGTERM, lambda *_: asked.append(1))
    signal.signal(signal.SIGCONT, lambda *_: None)
if listens == 'yes': listen()
print('ready', flush=True)
end = time.monotonic() + 50
while time.monotonic() < end and not asked:
    if listens == 'late' and polled.exists(): listen()
    time.sleep(0.02)
time.sleep(0.3)
pathlib.Path(os.environ['FINISHED']).write_text('asked %d' % len(asked))
""")

        def worker(*options, listens, wrapper=()):
            proc = subprocess.Popen(["/usr/bin/flock", str(queue), *wrapper, str(php), str(self.app / "artisan"), "queue:work", *options], stdout=subprocess.PIPE,
                                    start_new_session=True, env={"LISTENS": listens, "POLLED": str(polled), "FINISHED": str(finished)})
            self.addCleanup(proc.stdout.close)
            self.addCleanup(proc.wait)
            self.addCleanup(lambda: proc.poll() is None and os.killpg(proc.pid, signal.SIGKILL))
            self.assertEqual(proc.stdout.readline(), b"ready\n")
            return proc

        def left_alone(reason, *options, **how):
            staying = worker(*options, **how)
            with self.assertRaisesRegex(BackupError, f"^{reason}$"):
                capture(self.state, self.envelope)
            self.assertEqual((staying.poll(), finished.exists()), (None, False), "The worker must be alive and not asked")
            os.killpg(staying.pid, signal.SIGKILL)
            staying.wait()

        self.settings.update(mode="database-online", lock_timeout=0.3)
        with patch("paymenter_backups.maintenance.DATABASE_LOCK_WAIT", 0):
            left_alone("job-lock-busy", "--max-time=50", listens="yes")
        self.settings["mode"] = "full-quiesced"
        # Without pcntl the worker can't finish its job first, and timeout would pass the signal on to it.
        left_alone("job-lock-busy", "--max-time=50", listens="", wrapper=("/usr/bin/timeout", "--foreground", "60"))
        left_alone("continuous-worker-present", listens="yes")
        self.settings["lock_timeout"] = 3
        bounded = worker("--max-time=50", listens="late")
        from paymenter_backups import maintenance
        ask = getattr(maintenance, "ask_bounded_workers_to_finish", None)
        with patch.object(maintenance, "ask_bounded_workers_to_finish", create=True, side_effect=lambda *arguments: (ask(*arguments), polled.touch())):
            self.assertTrue(capture(self.state, self.envelope)["local_complete"], "The backup must run once the worker has left")
        self.assertEqual((bounded.wait(), finished.read_text()), (0, "asked 1"))

    def test_online_billing_window_defers_and_proven_unconfigured_hosts_still_capture(self):
        self.settings["mode"] = "database-online"
        lock = pathlib.Path(self.settings["job_lock_paths"][0])
        lock.chmod(0o600)
        crontab = self.envelope["tools"]["crontab"]
        now = time.time()
        guard_path = self.state.root / "billing-guard.json"
        guard = json.loads(guard_path.read_text())
        guard["instants"] = [now + 20, now + 172800]
        self.settings.update(job_lock_paths=[str(lock)])
        self.envelope["tools"]["crontab"] = crontab
        atomic_json(guard_path, guard)
        before = self.state.journals()
        with self.assertRaisesRegex(BackupError, "billing-window-protected"):
            capture(self.state, self.envelope)
        self.assertEqual(self.state.journals(), before)
        self.settings["job_lock_paths"] = []
        self.envelope["tools"]["crontab"] = fixed_reply(self.base / "no-jobs", "# no jobs")
        guard_path.unlink()
        self.assertTrue(capture(self.state, self.envelope)["local_complete"])
        from paymenter_backups.presentation import overview
        self.assertEqual(overview(self.state)["database_job_coordination"]["state"], "absent")

    def test_waiting_flock_launcher_is_not_a_writer_but_uncoordinated_php_is(self):
        from paymenter_backups.maintenance import coordination
        self.settings["mode"] = "database-online"
        lock = pathlib.Path(self.settings["job_lock_paths"][0])
        lock.chmod(0o600)
        php = self.script("sleeping-php", "import time; print('ready', flush=True); time.sleep(20)")
        # Spawn the launcher only once Backups owns the lock, immediately before its writer scan.
        from paymenter_backups.process import app_workers
        processes = []
        def scan(app, *args, **kwargs):
            if not processes:
                waiter = subprocess.Popen(["/usr/bin/flock", str(lock), str(php), str(self.app / "artisan"), "queue:work"],
                                          stdout=subprocess.PIPE, start_new_session=True)
                processes.append(waiter)
                until = time.monotonic() + 5
                while time.monotonic() < until:
                    if any("->" in line and str(waiter.pid) in line.split()
                           for line in pathlib.Path("/proc/locks").read_text().splitlines()):
                        break
                    time.sleep(0.01)
            return app_workers(app, *args, **kwargs)
        try:
            with patch("paymenter_backups.maintenance.app_workers", side_effect=scan):
                self.assertTrue(capture(self.state, self.envelope)["local_complete"])
            self.assertTrue(select.select([processes[0].stdout], [], [], 5)[0])
            self.assertEqual(processes[0].stdout.readline(), b"ready\n")
            # Stop the cooperating process, then start a real writer without any lock.
            os.killpg(processes[0].pid, signal.SIGTERM)
            processes[0].wait(timeout=5)
            writer = subprocess.Popen([str(php), str(self.app / "artisan"), "queue:work"],
                                      stdout=subprocess.PIPE, start_new_session=True)
            processes.append(writer)
            self.assertTrue(select.select([writer.stdout], [], [], 5)[0])
            self.assertEqual(writer.stdout.readline(), b"ready\n")
            with self.assertRaisesRegex(BackupError, "job-workers-running"):
                with coordination(self.state, self.envelope):
                    self.fail("a real writer was ignored")
        finally:
            for proc in processes:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGTERM)
                    proc.wait(timeout=5)
                proc.stdout.close()

    def test_billing_minute_and_stale_guard_refuse(self):
        now = time.time()
        guard_path = self.state.root / "billing-guard.json"
        guard = json.loads(guard_path.read_text())
        guard["instants"] = [now - 20, now + 172800]
        atomic_json(guard_path, guard)
        with self.assertRaisesRegex(BackupError, "billing-window-protected"):
            billing_admission(self.state, self.envelope, now)
        guard["generated_at"] -= 1000
        atomic_json(guard_path, guard)
        with self.assertRaisesRegex(BackupError, "billing-guard-stale"):
            billing_admission(self.state, self.envelope, now)

    def test_online_completes_with_coordinated_scheduler_and_continuous_systemd_queue(self):
        from paymenter_backups.process import app_workers, continuous_workers
        from paymenter_backups.requests import path as request_path, worker
        self.settings.update(mode="database-online", lock_timeout=0)
        scheduler = pathlib.Path(self.settings["job_lock_paths"][0])
        scheduler.chmod(0o600)
        queue = self.base / "continuous-queue.lock"
        queue.touch(mode=0o600)
        php = self.script("continuous-php", "import time; print('ready', flush=True); time.sleep(120)")
        for locked in (False, True):
            with self.subTest(locked=locked):
                self.settings.update(job_lock_paths=[str(scheduler)] + ([str(queue)] if locked else []))
                command = f"/usr/bin/php {self.app}/artisan --quiet -q --no-interaction -n queue:work"
                if locked:
                    command = f"/usr/bin/flock {queue} " + command
                show = (f"Id=paymenter-worker.service\nUser={os.getuid()}\nWorkingDirectory={self.app}\n"
                        f"DynamicUser=no\nLoadState=loaded\nRestart=always\n"
                        f"ExecStart={{ path=/usr/bin/php ; argv[]={command} ; ignore_errors=no ; }}\n")
                self.envelope["tools"]["systemctl"] = str(self.base / "continuous-systemctl")
                pathlib.Path(self.envelope["tools"]["systemctl"]).write_text(f"""#!/bin/sh
case " $* " in
*" --user "*|*" list-timers "*|*"InvocationID"*) exec {shlex.quote(EMPTY_SYSTEMCTL)} "$@" ;;
*" list-units "*) echo '[{{"unit": "paymenter-worker.service", "active": "active"}}]' ;;
*" list-unit-files "*) echo '[{{"unit_file": "paymenter-worker.service", "state": "enabled"}}]' ;;
*) printf '%s\\n' {shlex.quote(show)} ;;
esac
""")
                pathlib.Path(self.envelope["tools"]["systemctl"]).chmod(0o700)
                argv = [str(php), str(self.app / "artisan"), "--quiet", "-q", "--no-interaction", "-n", "queue:work"]
                if locked:
                    argv = ["/usr/bin/flock", str(queue), *argv]
                proc = subprocess.Popen(argv, cwd=self.app, stdout=subprocess.PIPE, start_new_session=True)
                try:
                    self.assertTrue(select.select([proc.stdout], [], [], 5)[0])
                    self.assertEqual(proc.stdout.readline(), b"ready\n")
                    request = create(self.state, arguments={"mode": "database-online"})
                    atomic_json(request_path(self.state, request["request_id"]), dict(request, status="launching"))
                    with scheduler.open("r+b") as held, patch("paymenter_backups.maintenance.DATABASE_LOCK_WAIT", 0):
                        fcntl.flock(held, fcntl.LOCK_EX)
                        waiting = worker(self.state, self.envelope, request["request_id"])
                    self.assertEqual((waiting["status"], waiting["error"]), ("deferred", "job-lock-busy"))
                    atomic_json(request_path(self.state, request["request_id"]), dict(request, status="launching"))
                    with patch("paymenter_backups.maintenance.DATABASE_LOCK_WAIT", 0):
                        result = worker(self.state, self.envelope, request["request_id"])
                    self.assertEqual(result["status"], "complete", result)
                    self.assertTrue(continuous_workers(self.app))
                    self.assertTrue(app_workers(self.app), "full backups must still see the live writer")
                    self.assertTrue(self.state.journals()[-1]["local_complete"])
                    self.assertIsNone(proc.poll(), "database capture must leave the queue running")
                    self.assertFalse((self.app / MARKERS[0]).exists())
                finally:
                    if proc.poll() is None:
                        os.killpg(proc.pid, signal.SIGTERM)
                    proc.wait(timeout=5)
                    proc.stdout.close()


class ServiceRecoveryTests(Fixture):
    def test_recovery_removes_down_then_bootstrap_and_is_idempotent(self):
        journal = self.journal()
        result = recover(self.state, execute=True)
        self.assertEqual(result[0]["action"], "recovered")
        self.assertFalse((self.app / MARKERS[0]).exists())
        self.assertFalse((self.app / MARKERS[1]).exists())
        self.assertEqual(recover(self.state, execute=True), [])

    def test_failed_dump_restores_service_retains_failure(self):
        self.envelope["tools"]["dump"] = str(self.script("faildump", "import sys;sys.exit(1)"))
        with self.assertRaisesRegex(BackupError, "child-failed"):
            capture(self.state, self.envelope)
        self.assertFalse((self.app / MARKERS[0]).exists())
        self.assertEqual(self.state.journals()[0]["phase"], "failed")
        self.assertFalse(list(self.state.root.rglob("client.cnf")))

    def test_failed_packaging_removes_only_its_own_partial_archive(self):
        self.settings["mode"] = "database-online"
        kept = capture(self.state, self.envelope)
        original_run = engine.run

        def fail_packaging(command, *args, **kwargs):
            if any(str(value).startswith("--use-compress-program=") for value in command):
                partial = pathlib.Path(command[command.index("-cf") + 1])
                partial.write_bytes(b"incomplete")
                partial.chmod(0o600)
                raise BackupError("controlled-packaging-failure")
            return original_run(command, *args, **kwargs)

        with patch.object(engine, "run", side_effect=fail_packaging), \
                self.assertRaisesRegex(BackupError, "controlled-packaging-failure"):
            capture(self.state, self.envelope)
        self.assertEqual(sorted(journal["phase"] for journal in self.state.journals()), ["complete", "failed"])
        self.assertEqual(list(self.state.root.rglob("*.partial")), [])
        failed = next(journal for journal in self.state.journals() if journal["phase"] == "failed")
        self.assertFalse((self.state.run_path(failed["run_id"]) / "payload").exists())
        verify(self.state, kept["run_id"])

    def test_operator_replacement_same_bytes_refuses_release(self):
        journal = self.journal()
        path = self.app / MARKERS[0]
        replacement = path.with_name("replacement")
        replacement.write_bytes(path.read_bytes())
        os.replace(replacement, path)
        with self.assertRaisesRegex(BackupError, "maintenance-ownership-uncertain"):
            cleanup(self.state, journal)
        self.assertTrue(path.exists())
        self.assertTrue((self.app / MARKERS[1]).exists())

    def test_failed_capture_retries_are_bounded(self):
        from paymenter_backups.requests import path as request_path, worker
        self.envelope["tools"]["dump"] = str(self.script("faildump", "raise SystemExit(1)"))
        request = create(self.state, arguments={"mode": "full-quiesced"})
        statuses = []
        for _ in range(3):
            item = json.loads(request_path(self.state, request["request_id"]).read_text())
            atomic_json(request_path(self.state, request["request_id"]), dict(item, status="launching"))
            statuses.append(worker(self.state, self.envelope, request["request_id"])["status"])
        self.assertEqual(statuses, ["deferred", "deferred", "failed"])
        self.assertEqual(len(self.state.journals()), 3)


if __name__ == "__main__":
    unittest.main()
