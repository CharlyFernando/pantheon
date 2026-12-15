"""Tests for visible Elios status and human startup guidance."""

import contextlib
import io
import json
import os
import subprocess
import sys
import time
from unittest import mock

from env import Env, SCRIPT
from pantheon import cli, elios, sessions, store


class EliosStatus(Env):
    def test_status_json_is_a_pure_read_with_no_daemon_or_systemd(self):
        with mock.patch.object(elios, "systemctl", side_effect=FileNotFoundError("no systemctl")):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(cli.main(["elios", "status", "--json"]), 0)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["schema"], 1)
        self.assertFalse(payload["alive"])
        self.assertIsNone(payload["last_tick"])
        self.assertFalse(payload["systemd"]["active"])
        self.assertIn("enabled", payload["systemd"])
        self.assertIn("path", payload)
        self.assertIn("agents", payload)
        self.assertFalse(os.path.exists(self.home))

    def test_tick_records_heartbeat_pid_and_resolved_agents(self):
        with elios.single(), mock.patch.object(elios, "systemctl") as systemctl:
            systemctl.return_value = subprocess.CompletedProcess([], 0, "ActiveState=active\nUnitFileState=enabled\nMainPID=123\n", "")
            elios.Elios().tick()
            saved = elios.load_state()
            self.assertEqual(saved["pid"], os.getpid())
            self.assertIsNotNone(sessions.parse_stamp(saved["last_tick"]))
            status = elios.status()
            self.assertTrue(status["alive"])
            self.assertEqual(status["pid"], os.getpid())
            self.assertTrue(status["systemd"]["enabled"])
            self.assertTrue(status["systemd"]["active"])
            self.assertEqual(status["path"], os.environ["PATH"])
            self.assertIn("claude", status["agents"])
        self.assertFalse(elios.status()["alive"], "an old PID or heartbeat is not a held lock")

    def test_human_list_and_approve_warn_without_starting_a_process(self):
        self.opened(self.alpha, "A-1")
        for command in (("list",), ("approve", "A-1", "--cast", "coder=claude:m1", "--cast", "reviewer=gentle:m2", "--cast", "qa=opencode:m3")):
            result = self.cli(self.alpha, *command)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Elios is not running", result.stderr)
            self.assertIn("systemctl --user start pantheon-elios", result.stderr)
        self.assertEqual(sessions.every(), [])
        self.assertFalse(os.path.exists(elios.state_path()))

    def test_agent_and_live_daemon_commands_do_not_warn(self):
        with elios.single(), contextlib.redirect_stderr(io.StringIO()) as errors, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["list", "--all"]), 0)
        self.assertEqual(errors.getvalue(), "")
        with mock.patch.dict(os.environ, {"PANTHEON_SESSION": "agent"}), contextlib.redirect_stderr(io.StringIO()) as errors, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["list", "--all"]), 0)
        self.assertEqual(errors.getvalue(), "")

    def test_install_does_not_enable_or_start_when_manual_elios_holds_lock(self):
        with elios.single(), mock.patch.object(elios, "systemctl") as systemctl:
            systemctl.return_value = subprocess.CompletedProcess([], 0, "ActiveState=inactive\nUnitFileState=disabled\nMainPID=0\n", "")
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": os.path.join(self.tmp.name, "xdg")}):
                lines = elios.install()
        self.assertIn("manual Elios", "\n".join(lines))
        self.assertFalse(any(call.args[0] in ("enable", "start") for call in systemctl.call_args_list))
        self.assertIn("loginctl enable-linger", "\n".join(lines))

    def test_status_resolves_executables_using_the_watchers_saved_path(self):
        state = {**elios.empty_state(), "path": "/watcher/bin", "last_tick": "2026-12-15T01:00:00Z", "pid": 99999999}
        os.makedirs(self.home, exist_ok=True)
        store.write_text(elios.state_path(), json.dumps(state))
        with mock.patch.object(elios.shutil, "which", return_value="/watcher/bin/claude") as which:
            payload = elios.status()
        self.assertFalse(payload["alive"])
        self.assertEqual(payload["agents"]["claude"]["executable"], "/watcher/bin/claude")
        self.assertTrue(all(call.kwargs["path"] == "/watcher/bin" for call in which.call_args_list))

    def test_running_service_is_visible_to_a_separate_cli_and_leaves_a_stale_heartbeat(self):
        service = subprocess.Popen(
            [sys.executable, "-I", SCRIPT, "elios", "--interval", "0.1"],
            env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        )
        try:
            deadline = time.monotonic() + 10
            while not (elios.load_state() or {}).get("last_tick") and time.monotonic() < deadline:
                time.sleep(0.02)
            result = self.cli(self.outside, "elios", "status", "--json")
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(result.stdout)
            self.assertTrue(payload["alive"])
            self.assertEqual(payload["pid"], service.pid)
            self.assertIsNotNone(sessions.parse_stamp(payload["last_tick"]))
            self.assertNotIn("Elios is not running", self.cli(self.outside, "list").stderr)
            before = elios.load_state()
            self.env["PANTHEON_SESSION"] = "agent"
            self.assertEqual(self.cli(self.outside, "elios", "status", "--json").returncode, 0)
            service.terminate()
            self.assertEqual(service.wait(timeout=10), 0)
            saved = elios.load_state()
            result = json.loads(self.ok(self.outside, "elios", "status", "--json"))
            self.assertFalse(result["alive"])
            self.assertEqual(result["last_tick"], saved["last_tick"])
            self.assertIsNone(result["pid"])
            self.assertEqual(elios.load_state(), saved)
            self.assertEqual(before["pid"], saved["pid"])
        finally:
            if service.poll() is None:
                service.kill()
                service.wait()
            service.stderr.close()

    def test_install_can_update_the_managed_elios(self):
        result = subprocess.CompletedProcess([], 0, f"ActiveState=active\nUnitFileState=enabled\nMainPID={os.getpid()}\n", "")
        with elios.single(), mock.patch.object(elios, "systemctl", return_value=result) as systemctl:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": os.path.join(self.tmp.name, "xdg")}):
                lines = elios.install()
        self.assertTrue(any(call.args[0] == "enable" for call in systemctl.call_args_list))
        self.assertIn("wrote", lines[0])

    def test_install_handles_a_legacy_lock_without_pid(self):
        for active in (True, False):
            with self.subTest(active=active):
                state = "active" if active else "inactive"
                result = subprocess.CompletedProcess([], 0, f"ActiveState={state}\nUnitFileState=enabled\nMainPID=123\n", "")
                with elios.single(), mock.patch.object(elios, "systemctl", return_value=result) as systemctl:
                    with open(os.path.join(self.home, "elios.lock"), "w", encoding="utf-8"):
                        pass
                    self.assertEqual(elios.lock_status(), (True, None))
                    with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": os.path.join(self.tmp.name, "xdg")}):
                        lines = elios.install()
                enabled = any(call.args[0] == "enable" for call in systemctl.call_args_list)
                self.assertEqual(enabled, active)
                self.assertIn("wrote" if active else "manual Elios", lines[0])

    def test_systemd_unavailable_is_explicit_and_does_not_hide_the_manual_watcher(self):
        failure = subprocess.CompletedProcess([], 1, "", "no user bus")
        with elios.single(), mock.patch.object(elios, "systemctl", return_value=failure):
            status = elios.status()
        self.assertTrue(status["alive"])
        self.assertEqual(status["systemd"]["error"], "no user bus")
        self.assertFalse(status["systemd"]["active"])
        self.assertIsNone(status["systemd"]["active_state"])
