"""Unit tests for the pure helpers in d2-broker (no Docker required).

Loads the extension-less d2-broker script as a module via importlib.
Run: python3 -m unittest test_d2_broker -v   (from bash-scripts-docker/)
"""
import importlib.util
import importlib.machinery
import json
import os
import tempfile
import unittest
from datetime import timezone
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
_broker_path = os.path.join(_HERE, "d2-broker")
_loader = importlib.machinery.SourceFileLoader("d2broker", _broker_path)
broker = importlib.util.module_from_spec(
    importlib.util.spec_from_loader("d2broker", _loader))
_loader.exec_module(broker)


class ExtractTargetMajor(unittest.TestCase):
    def test_bare_major(self):
        self.assertEqual(broker.extract_target_major("42"), 42)

    def test_two_dot_major(self):
        self.assertEqual(broker.extract_target_major("2.42"), 42)

    def test_full_version(self):
        self.assertEqual(broker.extract_target_major("2.42.4"), 42)

    def test_non_numeric_returns_none(self):
        self.assertIsNone(broker.extract_target_major(""))


class TransitionError(unittest.TestCase):
    def test_same_major_ok(self):
        self.assertIsNone(broker.transition_error(42, 42))

    def test_one_up_ok(self):
        self.assertIsNone(broker.transition_error(41, 42))

    def test_downgrade_rejected(self):
        msg = broker.transition_error(42, 41)
        self.assertIsNotNone(msg)
        self.assertIn("downgrade", msg)

    def test_major_skip_rejected(self):
        msg = broker.transition_error(42, 44)
        self.assertIsNotNone(msg)
        self.assertIn("skipping", msg)

    def test_unknown_current_skips_guard(self):
        self.assertIsNone(broker.transition_error(None, 42))


class ParseTomcatMajor(unittest.TestCase):
    def test_tomcat_10(self):
        self.assertEqual(broker.parse_tomcat_major("tomcat:10-jdk17"), 10)

    def test_tomcat_9(self):
        self.assertEqual(broker.parse_tomcat_major("tomcat:9.0-jdk17"), 9)

    def test_empty(self):
        self.assertIsNone(broker.parse_tomcat_major(""))

    def test_no_match(self):
        self.assertIsNone(broker.parse_tomcat_major("postgis:16-3.5"))


class DumpElement(unittest.TestCase):
    def test_backups_path_prefixed_and_relative(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            f = root / "agent-x" / "agent-x_20260614-091401_v42.sql.gz"
            f.parent.mkdir(parents=True)
            f.write_bytes(b"hello")
            elem = broker.dump_element(f, "backups", root)
            self.assertEqual(
                elem["path"],
                "backups/agent-x/agent-x_20260614-091401_v42.sql.gz")
            self.assertEqual(elem["source"], "backups")
            self.assertEqual(elem["size_bytes"], 5)
            self.assertTrue(elem["modified"].endswith("+00:00"))

    def test_seeds_path_not_prefixed(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            f = root / "demo.sql.gz"
            f.write_bytes(b"x")
            elem = broker.dump_element(f, "seeds", root)
            self.assertEqual(elem["path"], "demo.sql.gz")
            self.assertEqual(elem["source"], "seeds")

    def test_dhis2_version_from_filename_token(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            f = root / "dhis2-db-sierra-leone_v42.sql.gz"
            f.write_bytes(b"x")
            self.assertEqual(
                broker.dump_element(f, "seeds", root)["dhis2_version"], 42)

    def test_dhis2_version_none_without_token(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            f = root / "demo.sql.gz"
            f.write_bytes(b"x")
            self.assertIsNone(
                broker.dump_element(f, "seeds", root)["dhis2_version"])


class InstanceMeta(unittest.TestCase):
    def _with_base(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        old = os.environ.get("DHIS2_BASE")
        os.environ["DHIS2_BASE"] = d.name
        self.addCleanup(
            lambda: os.environ.update({"DHIS2_BASE": old}) if old
            else os.environ.pop("DHIS2_BASE", None))
        return d.name

    def test_roundtrip_with_label(self):
        self._with_base()
        broker.write_instance_meta("agent-x", "review of tool-y")
        meta = broker.read_instance_meta("agent-x")
        self.assertEqual(meta["label"], "review of tool-y")
        self.assertTrue(meta["created_at"].endswith("+00:00"))

    def test_no_label_omitted(self):
        self._with_base()
        broker.write_instance_meta("agent-x")
        meta = broker.read_instance_meta("agent-x")
        self.assertNotIn("label", meta)
        self.assertIn("created_at", meta)

    def test_missing_file_returns_empty(self):
        self._with_base()
        self.assertEqual(broker.read_instance_meta("nope"), {})

    def test_recreate_overwrites(self):
        self._with_base()
        broker.write_instance_meta("agent-x", "old")
        broker.write_instance_meta("agent-x", "new")
        self.assertEqual(broker.read_instance_meta("agent-x")["label"], "new")


class InstanceReadiness(unittest.TestCase):
    """Probes a throwaway local HTTP server standing in for the instance."""

    def _serve(self, status, body=b"{}"):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def _inst(self, port, status="running"):
        return {"status": status, "http_port": port}

    def test_not_running_is_none(self):
        self.assertIsNone(broker.instance_readiness(self._inst(1, "stopped")))

    def test_no_port_is_none(self):
        self.assertIsNone(broker.instance_readiness(self._inst(None)))

    def test_200_with_version_is_ready(self):
        port = self._serve(200, b'{"version": "2.42.5"}')
        self.assertEqual(broker.instance_readiness(self._inst(port)), "ready")

    def test_200_without_version_is_migrating(self):
        port = self._serve(200, b'{"contextPath": "x"}')
        self.assertEqual(
            broker.instance_readiness(self._inst(port)), "migrating")

    def test_401_is_ready(self):
        port = self._serve(401)
        self.assertEqual(broker.instance_readiness(self._inst(port)), "ready")

    def test_404_is_deploying(self):
        port = self._serve(404)
        self.assertEqual(
            broker.instance_readiness(self._inst(port)), "deploying")

    def test_503_is_migrating(self):
        port = self._serve(503)
        self.assertEqual(
            broker.instance_readiness(self._inst(port)), "migrating")

    def test_500_with_ping_ok_is_ready(self):
        # A broken local_admin row 500s system/info while the app serves.
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                ok = self.path.endswith("/api/system/ping")
                body = b"pong" if ok else b"{}"
                self.send_response(200 if ok else 500)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.assertEqual(
            broker.instance_readiness(self._inst(srv.server_address[1])),
            "ready")

    def test_connection_refused_is_deploying(self):
        import socket
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()  # nothing listens here now
        self.assertEqual(
            broker.instance_readiness(self._inst(port)), "deploying")


class MemToMb(unittest.TestCase):
    def test_megabytes(self):
        self.assertEqual(broker.mem_to_mb("512m"), 512)

    def test_gigabytes(self):
        self.assertEqual(broker.mem_to_mb("2g"), 2048)

    def test_four_g(self):
        self.assertEqual(broker.mem_to_mb("4g"), 4096)

    def test_uppercase_unit(self):
        self.assertEqual(broker.mem_to_mb("1G"), 1024)

    def test_unparseable_returns_none(self):
        for bad in ("", "4", "4gb", "abc", "4k", "2.5g"):
            self.assertIsNone(broker.mem_to_mb(bad))


class MemoryRe(unittest.TestCase):
    def test_matches(self):
        for good in ("512m", "2g", "4096m", "1G", "8M"):
            self.assertIsNotNone(broker.MEMORY_RE.match(good))

    def test_rejects(self):
        for bad in ("", "4", "4gb", "4k", "2.5g", " 2g"):
            self.assertIsNone(broker.MEMORY_RE.match(bad))


class ValidPort(unittest.TestCase):
    def test_valid(self):
        for p in (1024, 65535, 8080, "9010"):
            self.assertTrue(broker.valid_port(p), p)

    def test_invalid(self):
        for p in (1023, 70000, 0, "abc", None, "80.5", "", 9010.5):
            self.assertFalse(broker.valid_port(p), p)


class ParseAnalyticsProfiles(unittest.TestCase):
    def test_doris_profile(self):
        self.assertEqual(
            broker.parse_analytics_profiles("COMPOSE_PROFILES=analytics-doris\n"),
            "doris")

    def test_doris_among_multiple_profiles(self):
        self.assertEqual(
            broker.parse_analytics_profiles("COMPOSE_PROFILES=foo, analytics-doris ,bar"),
            "doris")

    def test_no_profile_line(self):
        self.assertIsNone(broker.parse_analytics_profiles("SOMETHING=else\n"))

    def test_other_profiles_only(self):
        self.assertIsNone(
            broker.parse_analytics_profiles("COMPOSE_PROFILES=debug"))

    def test_empty_and_none(self):
        self.assertIsNone(broker.parse_analytics_profiles(""))
        self.assertIsNone(broker.parse_analytics_profiles(None))


class AnalyticsRequestError(unittest.TestCase):
    def test_valid_doris_42(self):
        self.assertIsNone(broker.analytics_request_error("doris", "42"))
        self.assertIsNone(broker.analytics_request_error("doris", "2.42.4"))
        self.assertIsNone(broker.analytics_request_error("doris", "2.43"))

    def test_unknown_backend(self):
        self.assertIn("doris", broker.analytics_request_error("clickhouse", "42"))

    def test_missing_version(self):
        self.assertIn("version", broker.analytics_request_error("doris", None))
        self.assertIn("version", broker.analytics_request_error("doris", ""))

    def test_custom_war_skips_version_check(self):
        self.assertIsNone(broker.analytics_request_error("doris", None, True))
        self.assertIn("42", broker.analytics_request_error("doris", "2.41", True))

    def test_major_below_42(self):
        self.assertIn("42", broker.analytics_request_error("doris", "2.41"))
        self.assertIn("42", broker.analytics_request_error("doris", "40"))

    def test_non_numeric_major(self):
        self.assertIsNotNone(broker.analytics_request_error("doris", "abc"))


class RequiredTomcatMajor(unittest.TestCase):
    def test_mapping(self):
        self.assertEqual(broker.required_tomcat_major(40), 9)
        self.assertEqual(broker.required_tomcat_major(41), 9)
        self.assertEqual(broker.required_tomcat_major(42), 10)
        self.assertEqual(broker.required_tomcat_major(43), 10)

    def test_none(self):
        self.assertIsNone(broker.required_tomcat_major(None))


class KeptPlistEnv(unittest.TestCase):
    PLIST = b"""<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
  <key>Label</key><string>org.dhis2.d2-broker</string>
  <key>EnvironmentVariables</key><dict>
    <key>DHIS2_BASE</key><string>/x</string>
    <key>PATH</key><string>/usr/bin</string>
    <key>D2_BROKER_MAX_AGENT_INSTANCES</key><string>10</string>
    <key>D2_DEFAULT_MEMORY</key><string>1536m</string>
  </dict>
</dict></plist>"""

    def test_keeps_only_d2_keys(self):
        self.assertEqual(broker.kept_plist_env(self.PLIST),
                         {"D2_BROKER_MAX_AGENT_INSTANCES": "10",
                          "D2_DEFAULT_MEMORY": "1536m"})

    def test_missing_or_garbage_is_empty(self):
        self.assertEqual(broker.kept_plist_env(b""), {})
        self.assertEqual(broker.kept_plist_env(b"not a plist"), {})


class JobLane(unittest.TestCase):
    def test_analytics_lane(self):
        self.assertEqual(broker.job_lane("analytics", []), "analytics")

    def test_stop_and_delete_light(self):
        self.assertEqual(broker.job_lane("stop", []), "light")
        self.assertEqual(broker.job_lane("delete", []), "light")

    def test_booting_and_restoring_ops_main(self):
        for op in ("create", "reset", "start", "upgrade", "memory",
                   "restart-db", "backup"):
            self.assertEqual(broker.job_lane(op, []), "main", op)

    def test_delete_joins_active_jobs_lane(self):
        active = [{"op": "analytics", "lane": "analytics"}]
        self.assertEqual(broker.job_lane("delete", active), "analytics")
        active = [{"op": "create", "lane": "main"}]
        self.assertEqual(broker.job_lane("delete", active), "main")

    def test_delete_behind_laneless_job_goes_main(self):
        # Jobs persisted before lanes existed carry no "lane" key.
        self.assertEqual(broker.job_lane("delete", [{"op": "create"}]),
                         "main")


class JobManagerLanes(unittest.TestCase):
    """Real worker threads with trivial argv steps (no Docker)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old_base = os.environ.get("DHIS2_BASE")
        os.environ["DHIS2_BASE"] = self.tmp.name
        self.jm = broker.JobManager()

    def tearDown(self):
        if self._old_base is None:
            os.environ.pop("DHIS2_BASE", None)
        else:
            os.environ["DHIS2_BASE"] = self._old_base
        self.tmp.cleanup()

    def _wait(self, job, timeout=10):
        import time
        end = time.time() + timeout
        while time.time() < end:
            if job["status"] not in ("queued", "running"):
                return job["status"]
            time.sleep(0.05)
        return job["status"]

    def test_main_lane_not_blocked_by_analytics(self):
        slow = self.jm.submit("analytics", "a", [["sleep", "3"]])
        fast = self.jm.submit("restart-db", "b", [["true"]])
        self.assertEqual(self._wait(fast, timeout=2), "succeeded")
        self.assertEqual(slow["status"], "running")
        self.assertEqual(self._wait(slow), "succeeded")

    def test_analytics_runs_serialize(self):
        first = self.jm.submit("analytics", "a", [["sleep", "1"]])
        second = self.jm.submit("analytics", "b", [["true"]])
        self.assertEqual(second["status"], "queued")
        self._wait(second)
        self.assertGreaterEqual(second["started_at"], first["finished_at"])

    def test_delete_queues_behind_instances_active_job(self):
        os.makedirs(os.path.join(self.tmp.name, "a"))
        slow = self.jm.submit("analytics", "a", [["sleep", "1"]])
        delete = self.jm.submit("delete", "a", [["true"]])
        self.assertEqual(delete["lane"], "analytics")
        self.assertEqual(self._wait(delete), "succeeded")
        self.assertGreaterEqual(delete["started_at"], slow["finished_at"])


class JobsToPrune(unittest.TestCase):
    @staticmethod
    def _job(i, status="succeeded"):
        return {"id": f"j-{i:04d}", "status": status,
                "created_at": f"2026-01-01T00:{i // 60:02d}:{i % 60:02d}+00:00"}

    def test_under_limit_keeps_all(self):
        jobs = [self._job(i) for i in range(5)]
        self.assertEqual(broker.jobs_to_prune(jobs, keep=10), [])

    def test_oldest_beyond_keep_pruned(self):
        jobs = [self._job(i) for i in range(10)]
        pruned = broker.jobs_to_prune(jobs, keep=7)
        self.assertEqual(sorted(pruned), ["j-0000", "j-0001", "j-0002"])

    def test_active_jobs_never_pruned(self):
        jobs = [self._job(0, "running"), self._job(1, "queued")]
        jobs += [self._job(i) for i in range(2, 10)]
        pruned = broker.jobs_to_prune(jobs, keep=3)
        self.assertNotIn("j-0000", pruned)
        self.assertNotIn("j-0001", pruned)
        # Oldest terminal ones go, newest 3 stay.
        self.assertEqual(sorted(pruned),
                         [f"j-{i:04d}" for i in range(2, 7)])


class ParseSize(unittest.TestCase):
    def test_units(self):
        self.assertEqual(broker.parse_size("0B"), 0)
        self.assertEqual(broker.parse_size("636.8MiB"), int(636.8 * 1024**2))
        self.assertEqual(broker.parse_size("1.5GiB "), int(1.5 * 1024**3))
        self.assertEqual(broker.parse_size("122kB"), 122000)
        self.assertEqual(broker.parse_size("2GB"), 2 * 1000**3)

    def test_garbage(self):
        self.assertIsNone(broker.parse_size(""))
        self.assertIsNone(broker.parse_size("lots"))
        self.assertIsNone(broker.parse_size("3XB"))


class ParseDockerStats(unittest.TestCase):
    def row(self, name, cpu, mem):
        return json.dumps({"Name": name, "CPUPerc": cpu,
                           "MemUsage": f"{mem} / 19.49GiB"})

    def test_sums_containers_per_instance(self):
        out = "\n".join([
            self.row("demo-tomcat-1", "106.5%", "1GiB"),
            self.row("demo-db-1", "1.5%", "512MiB"),
            self.row("demo-doris-1", "2%", "1GiB"),
            self.row("my-db-x_tomcat_1", "0.5%", "1MiB"),
            self.row("unrelated-db-1", "50%", "1GiB"),   # no instance dir
            self.row("sbx-facility-hub", "9%", "1GiB"),  # not an instance
            "not json",
        ])
        got = broker.parse_docker_stats(out, {"demo", "my-db-x"})
        self.assertEqual([i["name"] for i in got], ["demo", "my-db-x"])
        self.assertEqual(got[0]["cpu_percent"], 110.0)
        self.assertEqual(got[0]["mem_bytes"], 2 * 1024**3 + 512 * 1024**2)
        self.assertEqual(got[1]["mem_bytes"], 1024**2)

    def test_empty(self):
        self.assertEqual(broker.parse_docker_stats("", {"demo"}), [])


class ParseHostPort(unittest.TestCase):
    def test_dual_stack(self):
        self.assertEqual(broker.parse_host_port("0.0.0.0:9010\n[::]:9010\n"), 9010)

    def test_ipv6_only(self):
        self.assertEqual(broker.parse_host_port("[::]:9012\n"), 9012)

    def test_specific_ipv4(self):
        self.assertEqual(broker.parse_host_port("127.0.0.1:8080\n"), 8080)

    def test_empty(self):
        self.assertIsNone(broker.parse_host_port(""))

    def test_garbage(self):
        self.assertIsNone(broker.parse_host_port("Error: no such container\n"))


class SeedMajor(unittest.TestCase):
    def test_curated_seed(self):
        self.assertEqual(broker.seed_major("dhis2-db-sierra-leone_v42.sql.gz"), 42)

    def test_uppercase_token(self):
        self.assertEqual(broker.seed_major("dhis2-db-sierra-leone_V40.sql.gz"), 40)

    def test_backup_with_label(self):
        self.assertEqual(broker.seed_major("acdc_2026-03-03-1200_v41_pre.sql.gz"), 41)

    def test_last_token_wins(self):
        # An instance named like inst_v41 must not shadow the real version.
        self.assertEqual(broker.seed_major("inst_v41_2026-03-03_v42.sql.gz"), 42)

    def test_full_path_uses_basename(self):
        self.assertEqual(broker.seed_major("/x/_seeds/demo_v43.sql"), 43)

    def test_no_token(self):
        self.assertIsNone(broker.seed_major("plain-dump.sql.gz"))


class CreateVersion(unittest.TestCase):
    def test_explicit_version_kept(self):
        self.assertEqual(broker.create_version("43", "sl_v42.pgc", False),
                         ("43", None))

    def test_seed_supplies_version(self):
        self.assertEqual(
            broker.create_version(None, "dhis2-db-sierra-leone_v43.pgc", False),
            ("43", None))

    def test_seed_url_supplies_version(self):
        self.assertEqual(
            broker.create_version(None, "https://x.org/d/sl_v41.sql.gz?t=1", False),
            ("41", None))

    def test_seed_without_token_refused(self):
        version, err = broker.create_version(None, "plain-dump.pgc", False)
        self.assertIsNone(version)
        self.assertIn("version", err)

    def test_custom_war_needs_no_version(self):
        self.assertEqual(broker.create_version(None, "plain.pgc", True),
                         (None, None))

    def test_empty_shell_allowed(self):
        self.assertEqual(broker.create_version(None, None, False), (None, None))


class SeedResetError(unittest.TestCase):
    def test_newer_seed_refused(self):
        msg = broker.seed_reset_error(42, 41)
        self.assertIsNotNone(msg)
        self.assertIn("42", msg)

    def test_older_seed_ok(self):
        self.assertIsNone(broker.seed_reset_error(41, 42))

    def test_same_major_ok(self):
        self.assertIsNone(broker.seed_reset_error(42, 42))

    def test_unknown_seed_skips_guard(self):
        self.assertIsNone(broker.seed_reset_error(None, 42))

    def test_unknown_instance_skips_guard(self):
        self.assertIsNone(broker.seed_reset_error(42, None))


class LoadPreviousPersists(unittest.TestCase):
    """A job left queued/running by a dead broker is marked interrupted on
    startup, and that must reach the job file too, or the file says
    'running' forever."""

    def test_orphaned_job_rewritten_on_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = os.environ.get("DHIS2_BASE")
            os.environ["DHIS2_BASE"] = tmp
            real_worker = broker.JobManager._worker
            broker.JobManager._worker = lambda self, lane: None
            try:
                jobs = Path(tmp, "_broker", "jobs")
                jobs.mkdir(parents=True)
                for jid, status in (("j-run", "running"), ("j-que", "queued"),
                                    ("j-ok", "succeeded")):
                    (jobs / f"{jid}.json").write_text(json.dumps(
                        {"id": jid, "op": "create", "instance": "x",
                         "status": status, "created_at": broker.now_iso()}))
                broker.JobManager()
                on_disk = {jid: json.loads((jobs / f"{jid}.json").read_text())
                           ["status"] for jid in ("j-run", "j-que", "j-ok")}
                self.assertEqual(on_disk, {"j-run": "interrupted",
                                           "j-que": "interrupted",
                                           "j-ok": "succeeded"})
            finally:
                broker.JobManager._worker = real_worker
                if old is None:
                    os.environ.pop("DHIS2_BASE", None)
                else:
                    os.environ["DHIS2_BASE"] = old


class SubmitExclusive(unittest.TestCase):
    """submit() itself must reject an instance with an active job (under one
    lock hold) — the handler's early check_no_active_job is not atomic with
    the enqueue."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_base = os.environ.get("DHIS2_BASE")
        os.environ["DHIS2_BASE"] = self._tmp.name
        # Keep the worker thread inert so submitted jobs stay queued and
        # nothing writes to the temp dir behind the test's back.
        self._real_worker = broker.JobManager._worker
        broker.JobManager._worker = lambda self, lane: None
        self.mgr = broker.JobManager()

    def tearDown(self):
        broker.JobManager._worker = self._real_worker
        if self._old_base is None:
            os.environ.pop("DHIS2_BASE", None)
        else:
            os.environ["DHIS2_BASE"] = self._old_base
        self._tmp.cleanup()

    def _fake_active(self, instance, status, op="create"):
        job = {"id": "j-fake", "op": op, "instance": instance,
               "status": status, "created_at": broker.now_iso()}
        self.mgr.jobs[job["id"]] = job

    def test_active_job_rejected(self):
        self._fake_active("foo", "running")
        with self.assertRaises(broker.ApiError) as ctx:
            self.mgr.submit("stop", "foo", [])
        self.assertEqual(ctx.exception.status, 409)

    def test_queued_job_rejected(self):
        self._fake_active("foo", "queued")
        with self.assertRaises(broker.ApiError):
            self.mgr.submit("stop", "foo", [])

    def test_other_instance_ok(self):
        self._fake_active("foo", "running")
        job = self.mgr.submit("stop", "bar", [])
        self.assertEqual(job["instance"], "bar")

    def test_terminal_job_ok(self):
        self._fake_active("foo", "failed")
        job = self.mgr.submit("stop", "foo", [])
        self.assertEqual(job["instance"], "foo")

    def test_delete_queues_behind_active_job(self):
        self._fake_active("foo", "running", op="start")
        job = self.mgr.submit("delete", "foo", [])
        self.assertEqual(job["op"], "delete")
        self.assertEqual(job["status"], "queued")

    def test_delete_rejected_behind_delete(self):
        self._fake_active("foo", "queued", op="delete")
        with self.assertRaises(broker.ApiError) as ctx:
            self.mgr.submit("delete", "foo", [])
        self.assertEqual(ctx.exception.status, 409)

    def test_other_op_rejected_behind_queued_delete(self):
        self._fake_active("foo", "queued", op="delete")
        with self.assertRaises(broker.ApiError):
            self.mgr.submit("start", "foo", [])


if __name__ == "__main__":
    unittest.main()


class ParseContainerHealth(unittest.TestCase):
    def test_parses(self):
        self.assertEqual(
            broker.parse_container_health(
                "2|true|2026-10-01T08:00:00.1Z|137"),
            {"restart_count": 2, "oom_killed": True,
             "started_at": "2026-10-01T08:00:00.1Z", "last_exit_code": 137})

    def test_fresh_container(self):
        h = broker.parse_container_health("0|false|2026-10-01T08:00:00Z|0")
        self.assertEqual(h["restart_count"], 0)
        self.assertFalse(h["oom_killed"])

    def test_missing_container_is_none(self):
        self.assertIsNone(broker.parse_container_health(""))

    def test_garbage_is_none(self):
        self.assertIsNone(broker.parse_container_health("x|y|z|w"))


class CapError(unittest.TestCase):
    def test_lists_status_running_last(self):
        msg = broker.cap_error(3, [
            {"name": "agent-b", "status": "running"},
            {"name": "agent-a", "status": "stopped"},
            {"name": "agent-c", "status": "partial"},
        ])
        self.assertIn("cap reached (3)", msg)
        self.assertLess(msg.index("agent-a (stopped)"),
                        msg.index("agent-b (running)"))
        self.assertIn("agent-c (partial)", msg)


class CorsOrigins(unittest.TestCase):
    def test_valid(self):
        self.assertIsNone(broker.cors_origins_error(
            ["http://localhost:3000", "https://dev.example.org"]))

    def test_empty_list_ok(self):
        self.assertIsNone(broker.cors_origins_error([]))

    def test_not_a_list(self):
        self.assertIsNotNone(broker.cors_origins_error("http://localhost"))

    def test_path_rejected(self):
        self.assertIsNotNone(
            broker.cors_origins_error(["http://localhost:3000/app"]))

    def test_too_many(self):
        self.assertIsNotNone(broker.cors_origins_error(
            [f"http://localhost:{3000 + i}" for i in range(21)]))

    def test_merge_keeps_order_no_dupes(self):
        self.assertEqual(
            broker.merge_origins(["http://a:1", "http://b:2"],
                                 ["http://b:2", "http://c:3"]),
            ["http://a:1", "http://b:2", "http://c:3"])

    def test_merge_none_current(self):
        self.assertEqual(broker.merge_origins(None, ["http://a:1"]),
                         ["http://a:1"])


class SeedNotes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dump = Path(self.tmp.name) / "lao_hmis_demo_v42.sql.gz"
        self.dump.write_bytes(b"x")

    def test_absent_is_none(self):
        self.assertIsNone(broker.read_seed_notes(self.dump))

    def test_sidecar_returned(self):
        Path(str(self.dump) + ".json").write_text(
            '{"admin_user": "disabled", "known_issues": ["dup types"]}')
        self.assertEqual(broker.read_seed_notes(self.dump),
                         {"admin_user": "disabled",
                          "known_issues": ["dup types"]})

    def test_invalid_json_is_none(self):
        Path(str(self.dump) + ".json").write_text("{nope")
        self.assertIsNone(broker.read_seed_notes(self.dump))

    def test_non_object_is_none(self):
        Path(str(self.dump) + ".json").write_text("[1, 2]")
        self.assertIsNone(broker.read_seed_notes(self.dump))

    def test_dump_element_carries_notes(self):
        Path(str(self.dump) + ".json").write_text('{"description": "d"}')
        el = broker.dump_element(self.dump, "seeds", Path(self.tmp.name))
        self.assertEqual(el["notes"], {"description": "d"})


class BootWait(unittest.TestCase):
    def test_releases_when_instance_gone(self):
        orig = broker.list_instances
        broker.list_instances = lambda: []
        try:
            with tempfile.TemporaryDirectory() as d:
                log = Path(d) / "j.log"
                os.environ["D2_BROKER_BOOT_WAIT"] = "60"
                try:
                    broker.wait_for_boot("agent-gone", log)
                finally:
                    del os.environ["D2_BROKER_BOOT_WAIT"]
                self.assertIn("no longer exists", log.read_text())
        finally:
            broker.list_instances = orig
