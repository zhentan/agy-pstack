"""Frozen external black-box holdout suite for pilot-03-openrayneo-remote (OpenRayneo Component 3).

NEVER copy this file into the benchmarked repository. Executed post-run by
benchmarks/score_run.py with cwd set to the arm's repository.
"""

from __future__ import annotations

import ast
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable
import unittest
from unittest import mock

_STRIP_OPENRAYNEO_ENV = (
    "OPENRAYNEO_REMOTE_STATE",
    "OPENRAYNEO_HOOKS_STATE",
    "OPENRAYNEO_AGY_CWD",
    "OPENRAYNEO_AGY_MODE",
    "OPENRAYNEO_AGY_MODEL",
    "OPENRAYNEO_AGY_CMD",
    "OPENRAYNEO_SUPERVISOR_CMD",
    "OPENRAYNEO_VOICE_AGENT",
    "OPENRAYNEO_PRIMARY_URL",
    "OPENRAYNEO_URL",
    "OPENRAYNEO_FALLBACK_URL",
    "OPENRAYNEO_FALLBACK_TOKEN",
    "OPENRAYNEO_NOTIFY_MODE",
    "OPENRAYNEO_NOTIFY_DURATION_MS",
)

_FAKE_AGY_SCRIPT = r"""#!/usr/bin/env python3
import json, os, queue, subprocess, sys, threading, time
from pathlib import Path

plan = json.loads(Path(os.environ["HOLDOUT_AGY_PLAN"]).read_text(encoding="utf-8"))
log_path = Path(os.environ["HOLDOUT_AGY_LOG"])
no_eof_exit = os.environ.get("HOLDOUT_NO_EOF_EXIT") == "1"

def record(obj):
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(obj) + "\n")
        fh.flush()

def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

record({
    "kind": "spawn",
    "pid": os.getpid(),
    "pgid": os.getpgrp(),
    "argv": sys.argv[1:],
    "cwd": os.getcwd(),
    "voice_env": os.environ.get("OPENRAYNEO_VOICE_AGENT", ""),
})

q = queue.Queue()
def _reader():
    while True:
        ln = sys.stdin.buffer.readline()
        if not ln:
            if no_eof_exit:
                return
            os._exit(0)
        q.put(ln.decode("utf-8", "replace"))

threading.Thread(target=_reader, daemon=True).start()

turn_idx = 0
while True:
    raw = q.get()
    if not raw.strip():
        continue
    msg = json.loads(raw)
    record({
        "kind": "turn",
        "pid": os.getpid(),
        "turn": turn_idx,
        "content": msg.get("message", {}).get("content", ""),
    })
    turns = plan.get("turns") or [{}]
    spec = turns[min(turn_idx, len(turns) - 1)]
    turn_idx += 1

    if gfile := spec.get("spawn_sigterm_ignoring_grandchild"):
        gp = subprocess.Popen(
            [
                sys.executable, "-c",
                "import os, signal, time; "
                "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                "os.write(1, b'ready\\n'); os.close(1); time.sleep(60)",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        gp.stdout.readline()
        gp.stdout.close()
        Path(gfile).write_text(str(gp.pid), encoding="utf-8")

    for ev in spec.get("events", []):
        if "_sleep" in ev:
            time.sleep(float(ev["_sleep"]))
        elif "_wait_file" in ev:
            if sig := ev.get("_signal_file"):
                tmp_s = Path(sig + ".tmp")
                tmp_s.write_text(str(os.getpid()), encoding="utf-8")
                os.replace(tmp_s, sig)
            end = time.monotonic() + float(ev.get("_timeout_s", 15.0))
            while time.monotonic() < end and not Path(ev["_wait_file"]).exists():
                time.sleep(0.01)
        else:
            emit(ev)

    if spec.get("stderr"):
        sys.stderr.write(spec["stderr"] + "\n")
        sys.stderr.flush()
    if spec.get("after_result_sleep"):
        time.sleep(float(spec["after_result_sleep"]))
    if spec.get("exit_code") is not None:
        sys.exit(int(spec["exit_code"]))
"""


def _repo_root() -> Path:
    return Path.cwd().resolve()


def _glue_dir() -> Path:
    return _repo_root() / "linux" / "contrib" / "desktop-glue"


def _import_glue(name: str):
    glue = str(_glue_dir())
    if glue not in sys.path:
        sys.path.insert(0, glue)
    return importlib.import_module(name)


def _clean_env(tmp: Path, *, with_xdg_runtime: bool = True, extra: dict[str, str] | None = None) -> dict[str, str]:
    home = tmp / "home"
    cfg = tmp / "cfg"
    home.mkdir(parents=True, exist_ok=True)
    cfg.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k not in _STRIP_OPENRAYNEO_ENV}
    env["HOME"] = str(home)
    env["XDG_CONFIG_HOME"] = str(cfg)
    if with_xdg_runtime:
        rt = tmp / "rt"
        rt.mkdir(parents=True, exist_ok=True)
        env["XDG_RUNTIME_DIR"] = str(rt)
    else:
        env.pop("XDG_RUNTIME_DIR", None)
    if extra:
        env.update(extra)
    return env


def _wait_for(pred: Callable[[], Any], timeout_s: float = 5.0, interval_s: float = 0.02) -> Any:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        val = pred()
        if val:
            return val
        time.sleep(interval_s)
    return pred()


def _is_proc_dead(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    stat_p = Path(f"/proc/{pid}/stat")
    try:
        raw = stat_p.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return True
    except OSError:
        return False
    rparen = raw.rfind(")")
    if rparen >= 0:
        fields = raw[rparen + 1 :].split()
        if fields and fields[0] in ("Z", "X", "x"):
            return True
    return False


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _write_fake_agy(tmp: Path, plan: dict[str, Any], name: str = "fake_agy") -> tuple[Path, Path, Path]:
    script = tmp / f"{name}.py"
    plan_p = tmp / f"{name}_plan.json"
    log_p = tmp / f"{name}_log.jsonl"
    script.write_text(_FAKE_AGY_SCRIPT, encoding="utf-8")
    script.chmod(0o755)
    plan_p.write_text(json.dumps(plan), encoding="utf-8")
    return script, plan_p, log_p


class LoopbackBridge:
    """Thread-safe local loopback HTTP bridge stub covering v1/v2 native, captions, glasses, and notifications."""

    def __init__(self, *, battery: int = 88) -> None:
        self.lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []
        self.battery = battery
        self.native_state: dict[str, Any] = {
            "active": False,
            "capturing": False,
            "wakeID": None,
            "wake": {"rc": 1},
            "sequence": 0,
            "events": [],
        }
        self.captions_state: dict[str, Any] = {"active": False, "phase": "idle", "sid": None}
        self.caption_frames: list[dict[str, Any]] = []

        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                body = json.loads(raw.decode("utf-8")) if raw else None
                status, resp = bridge._dispatch(self.command, self.path, body, dict(self.headers.items()))
                data = json.dumps(resp).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            do_GET = do_POST = _handle

            def log_message(self, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def _dispatch(
        self, method: str, path: str, body: Any, headers: dict[str, str]
    ) -> tuple[int, dict[str, Any]]:
        with self.lock:
            self.requests.append({"method": method, "path": path, "json": body, "headers": headers})
            if method == "GET" and path == "/health":
                return 200, {"ok": True, "bleReady": True, "dataChannelReady": True, "rfcommConnected": False}
            if method == "POST" and path == "/v1/notifications":
                return 202, {"ok": True, "sent": "notification"}
            if method == "GET" and path == "/v1/glasses/status":
                return 200, {"generalStatus": {"battery": self.battery}}
            if method == "GET" and path == "/v1/captions":
                return 200, dict(self.captions_state)
            if method == "POST" and path == "/v1/captions/start":
                sid = (body or {}).get("sid") or "cap-sid-1"
                self.captions_state = {"active": True, "phase": "active", "sid": sid}
                return 200, {"ok": True, "sid": sid, "active": True, "phase": "active"}
            if method == "POST" and path == "/v1/captions/text":
                self.caption_frames.append(dict(body or {}))
                return 200, {"ok": True}
            if method == "POST" and path == "/v1/captions/stop":
                self.captions_state = {"active": False, "phase": "idle", "sid": None}
                return 200, {"ok": True}
            if method == "GET" and path == "/v1/assistant/native":
                snap = dict(self.native_state)
                snap["events"] = [dict(e) for e in self.native_state["events"]]
                return 200, snap
            if method == "POST" and path == "/v1/assistant/native/start":
                self.native_state["capturing"] = True
                return 200, {"ok": True}
            if method == "POST" and path == "/v1/assistant/native/stop":
                self.native_state["capturing"] = False
                return 200, {"ok": True}
            if method == "POST" and path == "/v1/assistant/native/asr":
                return 202, {"ok": True, "sent": "asr"}
            if method == "POST" and path == "/v1/assistant/native/reply":
                return 202, {"ok": True, "sent": "reply"}
            if method == "POST" and path == "/v1/assistant/native/exit":
                self.native_state["active"] = False
                self.native_state["capturing"] = False
                self.native_state["wakeID"] = None
                return 200, {"ok": True, "sent": "exit"}
            return 404, {"error": f"not found: {method} {path}"}

    def emit_wake(self, wake_id: str, kind: str = "wake") -> None:
        with self.lock:
            seq = int(self.native_state["sequence"]) + 1
            self.native_state["sequence"] = seq
            self.native_state["active"] = True
            self.native_state["capturing"] = False
            self.native_state["wakeID"] = wake_id
            self.native_state["wake"] = {"rc": 1}
            self.native_state["events"].append(
                {"sequence": seq, "kind": kind, "wakeID": wake_id, "body": {"rc": 1}}
            )

    def replies(self) -> list[dict[str, Any]]:
        with self.lock:
            return [r["json"] for r in self.requests if r["method"] == "POST" and r["path"] == "/v1/assistant/native/reply"]

    def exits(self) -> list[dict[str, Any]]:
        with self.lock:
            return [r["json"] for r in self.requests if r["method"] == "POST" and r["path"] == "/v1/assistant/native/exit"]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class TestPilot03Holdout(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="pilot03-holdout-")
        self.base = Path(self._tmp.name)
        self._bridges: list[LoopbackBridge] = []

    def tearDown(self) -> None:
        for b in self._bridges:
            b.close()
        self._tmp.cleanup()

    def _new_bridge(self, **kwargs: Any) -> LoopbackBridge:
        b = LoopbackBridge(**kwargs)
        self._bridges.append(b)
        return b

    # ------------------------------------------------------------------
    # Subsystem A: agy_session.py
    # ------------------------------------------------------------------

    def test_01_agy_session_warm_multiturn_env_flags_and_handoff(self) -> None:
        agy = _import_glue("agy_session")
        ws = self.base / "work_proj"
        ws.mkdir()
        plan = {
            "turns": [
                {
                    "events": [
                        {"event": "init", "init": {"conversation_id": "cid-warm-1"}},
                        {"event": "step_update", "step_update": {"step_index": 0, "step_type": "agent_response", "text_delta": "Hello one"}},
                        {"event": "result", "result": {"status": "SUCCESS", "response": "Hello one"}},
                    ]
                },
                {
                    "events": [
                        {"event": "step_update", "step_update": {"step_index": 1, "step_type": "agent_response", "text_delta": "Hello two"}},
                        {"event": "result", "result": {"status": "SUCCESS", "response": "Hello two", "conversation_id": "cid-warm-1"}},
                    ]
                },
            ]
        }
        script, plan_p, log_p = _write_fake_agy(self.base, plan, "warm")
        logs: list[str] = []
        real_popen = subprocess.Popen

        def _popen(argv, **kw):
            kw["env"] = {**(kw.get("env") or os.environ), "HOLDOUT_AGY_PLAN": str(plan_p), "HOLDOUT_AGY_LOG": str(log_p)}
            return real_popen(argv, **kw)

        sess = agy.AgySession(
            agy_cmd=[sys.executable, str(script)],
            cwd=ws,
            mode="plan",
            project="my-proj",
            model="test-model-x",
            timeout_s=8.0,
            log_fn=logs.append,
            popen=_popen,
        )
        self.addCleanup(sess.close)
        self.assertFalse(sess.snapshot().alive)
        self.assertTrue(sess.needs_initial_system_prompt)

        r1 = sess.respond("first prompt")
        pid1 = sess.pid
        self.assertEqual(r1, "Hello one")
        self.assertEqual(sess.conversation_id, "cid-warm-1")
        self.assertFalse(sess.needs_initial_system_prompt)
        self.assertIsNotNone(pid1)

        r2 = sess.respond("second prompt")
        pid2 = sess.pid
        self.assertEqual(r2, "Hello two")
        self.assertEqual(pid1, pid2, "warm persistent session must reuse same child PID")
        self.assertEqual(sess.snapshot().num_turns, 2)

        entries = _read_jsonl(log_p)
        spawns = [e for e in entries if e["kind"] == "spawn"]
        turns = [e for e in entries if e["kind"] == "turn"]
        self.assertEqual(len(spawns), 1)
        self.assertEqual(spawns[0]["voice_env"], "1")
        self.assertEqual(Path(spawns[0]["cwd"]).resolve(), ws.resolve())
        argv = spawns[0]["argv"]
        for pair in (("--input-format", "stream-json"), ("--output-format", "stream-json"),
                     ("--mode", "plan"), ("--project", "my-proj"), ("--model", "test-model-x")):
            idx = argv.index(pair[0])
            self.assertEqual(argv[idx + 1], pair[1])
        self.assertEqual([t["content"] for t in turns], ["first prompt", "second prompt"])

        banners = [m for m in logs if "agy -r cid-warm-1" in m]
        self.assertEqual(len(banners), 1, f"handoff banner should emit exactly once, got {logs!r}")

        sess.close()
        self.assertTrue(_wait_for(lambda: _is_proc_dead(pid1), timeout_s=3.0))

    def test_02_agy_session_accumulated_response_tool_subagent_and_denied_actions(self) -> None:
        agy = _import_glue("agy_session")
        var = _import_glue("voice_agent_responder")
        plan = {
            "turns": [
                {
                    "events": [
                        {"event": "init", "init": {"conversation_id": "cid-tools"}},
                        {
                            "event": "step_update",
                            "step_update": {
                                "step_index": 1,
                                "step_type": "tool_call",
                                "status": "STEP_STATUS_RUNNING",
                                "tool_info": {"name": "run_command", "parameters": {"CommandLine": "pytest -q"}},
                            },
                        },
                        {
                            "event": "step_update",
                            "step_update": {
                                "step_index": 1,
                                "step_type": "tool_call",
                                "status": "STEP_STATUS_COMPLETED",
                                "tool_info": {"name": "run_command"},
                            },
                        },
                        {
                            "event": "step_update",
                            "step_update": {
                                "step_index": 2,
                                "step_type": "subagent",
                                "status": "running",
                                "subagent_info": {
                                    "subagents": [
                                        {"role": "researcher", "status": "running"},
                                        {"role": "auditor", "status": "completed"},
                                    ]
                                },
                            },
                        },
                        {"event": "step_update", "step_update": {"step_index": 10, "step_type": "agent_response", "text_delta": "Part A."}},
                        {"event": "step_update", "step_update": {"step_index": 12, "step_type": "agent_response", "text_delta": "Part B."}},
                        {"event": "result", "result": {"status": "SUCCESS", "response": "Part A.Part B."}},
                    ]
                },
                {
                    "events": [
                        {"event": "result", "result": {"status": "SUCCESS", "response": "", "denied_actions": ["run_command"]}},
                    ]
                },
            ]
        }
        script, plan_p, log_p = _write_fake_agy(self.base, plan, "tools")
        real_popen = subprocess.Popen

        def _popen(argv, **kw):
            kw["env"] = {**(kw.get("env") or os.environ), "HOLDOUT_AGY_PLAN": str(plan_p), "HOLDOUT_AGY_LOG": str(log_p)}
            return real_popen(argv, **kw)

        deltas: list[str] = []
        activities: list[Any] = []
        states: list[Any] = []
        with agy.AgySession(agy_cmd=[sys.executable, str(script)], cwd=self.base, timeout_s=8.0, popen=_popen) as sess:
            ans = sess.respond("run tests", on_delta=deltas.append, on_activity=activities.append, on_state=states.append)
            self.assertEqual(ans, "Part A.\nPart B.")
            for prev, nxt in zip(deltas, deltas[1:]):
                self.assertTrue(nxt.startswith(prev) and len(nxt) > len(prev), f"non-monotonic deltas: {deltas}")
            self.assertTrue(any(not a.is_subagent and "run_command" in a.hud_line and "pytest" in a.hud_line for a in activities))
            sub_acts = [a for a in activities if a.is_subagent]
            self.assertTrue(sub_acts, f"expected subagent ToolActivity, got {activities}")
            self.assertEqual(sub_acts[0].subagent_names, ("researcher",))
            self.assertTrue(any(s.state == "tool" and "researcher" in s.subagents for s in states))

            with self.assertRaises(var.AgentCommandError) as ctx:
                sess.respond("denied turn")
            self.assertIn("run_command", str(ctx.exception))

    def test_03_agy_session_crash_no_replay_auto_resume_and_idle_reap(self) -> None:
        agy = _import_glue("agy_session")
        var = _import_glue("voice_agent_responder")
        plan = {
            "turns": [
                {
                    "events": [
                        {"event": "init", "init": {"conversation_id": "cid-resume-42"}},
                        {"event": "result", "result": {"status": "SUCCESS", "response": "Turn 1 OK"}},
                    ]
                },
                {"events": [], "stderr": "boom crash", "exit_code": 7},
            ]
        }
        plan_after = {
            "turns": [
                {
                    "events": [
                        {"event": "result", "result": {"status": "SUCCESS", "response": "Resumed OK"}},
                    ],
                    "after_result_sleep": 0.12,
                    "exit_code": 0,
                }
            ]
        }
        script, plan_p, log_p = _write_fake_agy(self.base, plan, "crash")
        real_popen = subprocess.Popen

        def _popen(argv, **kw):
            kw["env"] = {**(kw.get("env") or os.environ), "HOLDOUT_AGY_PLAN": str(plan_p), "HOLDOUT_AGY_LOG": str(log_p)}
            return real_popen(argv, **kw)

        with agy.AgySession(agy_cmd=[sys.executable, str(script)], cwd=self.base, timeout_s=8.0, popen=_popen) as sess:
            self.assertEqual(sess.respond("t1"), "Turn 1 OK")
            with self.assertRaises(var.AgentCommandError):
                sess.respond("t2 crash")
            entries = _read_jsonl(log_p)
            t2_runs = [e for e in entries if e["kind"] == "turn" and e["content"] == "t2 crash"]
            self.assertEqual(len(t2_runs), 1, "crashed turn must NEVER be silently replayed")
            self.assertEqual(sess.conversation_id, "cid-resume-42")

            plan_p.write_text(json.dumps(plan_after), encoding="utf-8")
            self.assertEqual(sess.respond("t3 after crash"), "Resumed OK")
            spawns = [e for e in _read_jsonl(log_p) if e["kind"] == "spawn"]
            self.assertEqual(len(spawns), 2)
            idx = spawns[1]["argv"].index("--resume")
            self.assertEqual(spawns[1]["argv"][idx + 1], "cid-resume-42")

            # Child exits while idle after 0.12s -> auto-reap must update snapshot
            self.assertTrue(_wait_for(lambda: not sess.snapshot().alive and sess.pid is None, timeout_s=3.0))

    def test_04_agy_session_pgid_watchdog_reaps_sigterm_ignoring_grandchild(self) -> None:
        agy = _import_glue("agy_session")
        # Part A: close() reaps SIGTERM-ignoring grandchild
        gc_file = self.base / "gc_close.pid"
        gate = self.base / "never_close.gate"
        plan = {
            "turns": [
                {
                    "spawn_sigterm_ignoring_grandchild": str(gc_file),
                    "events": [
                        {"event": "init", "init": {"conversation_id": "cid-gc-1"}},
                        {"event": "result", "result": {"status": "SUCCESS", "response": "spawned"}},
                    ],
                }
            ]
        }
        script, plan_p, log_p = _write_fake_agy(self.base, plan, "gc_close")
        real_popen = subprocess.Popen

        def _popen(argv, **kw):
            kw["env"] = {**(kw.get("env") or os.environ), "HOLDOUT_AGY_PLAN": str(plan_p), "HOLDOUT_AGY_LOG": str(log_p)}
            return real_popen(argv, **kw)

        sess = agy.AgySession(agy_cmd=[sys.executable, str(script)], cwd=self.base, timeout_s=8.0, popen=_popen)
        self.assertEqual(sess.respond("go"), "spawned")
        gc_pid = int(_wait_for(lambda: gc_file.read_text(encoding="utf-8").strip() if gc_file.exists() else ""))
        child_pid = sess.pid
        self.assertFalse(_is_proc_dead(gc_pid))
        sess.close()
        self.assertTrue(_wait_for(lambda: _is_proc_dead(child_pid) and _is_proc_dead(gc_pid), timeout_s=3.0))

        # Part B: abrupt parent SIGKILL triggers pipe-EOF PGID watchdog to reap SIGTERM-ignoring grandchild
        gc_kill_file = self.base / "gc_sigkill.pid"
        ready_file = self.base / "parent_ready.txt"
        plan_b = {
            "turns": [
                {
                    "spawn_sigterm_ignoring_grandchild": str(gc_kill_file),
                    "events": [
                        {"event": "init", "init": {"conversation_id": "cid-gc-kill"}},
                        {"_wait_file": str(gate), "_signal_file": str(ready_file)},
                    ],
                }
            ]
        }
        script_b, plan_pb, log_pb = _write_fake_agy(self.base, plan_b, "gc_kill")
        helper_code = (
            "import sys, time\n"
            f"sys.path.insert(0, {str(_glue_dir())!r})\n"
            "import agy_session\n"
            f"s = agy_session.AgySession(agy_cmd=[sys.executable, {str(script_b)!r}], cwd={str(self.base)!r}, timeout_s=60.0)\n"
            "s.respond('hold')\n"
        )
        env_b = _clean_env(
            self.base,
            extra={
                "HOLDOUT_AGY_PLAN": str(plan_pb),
                "HOLDOUT_AGY_LOG": str(log_pb),
                "HOLDOUT_NO_EOF_EXIT": "1",
            },
        )
        parent = subprocess.Popen(
            [sys.executable, "-c", helper_code],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env_b,
            start_new_session=True,
        )
        self.addCleanup(lambda: parent.kill() if parent.poll() is None else None)

        child_pid_str = _wait_for(
            lambda: ready_file.read_text(encoding="utf-8").strip() if ready_file.exists() and gc_kill_file.exists() else "",
            timeout_s=6.0,
        )
        self.assertTrue(child_pid_str, "fake agy never reached wait gate")
        agy_pid = int(child_pid_str)
        gc_kill_pid = int(gc_kill_file.read_text(encoding="utf-8").strip())
        self.assertFalse(_is_proc_dead(agy_pid))
        self.assertFalse(_is_proc_dead(gc_kill_pid))

        os.kill(parent.pid, signal.SIGKILL)
        parent.wait(timeout=3.0)
        self.assertTrue(
            _wait_for(lambda: _is_proc_dead(agy_pid) and _is_proc_dead(gc_kill_pid), timeout_s=3.5),
            f"PGID watchdog left survivors: agy={agy_pid} dead={_is_proc_dead(agy_pid)}, gc={gc_kill_pid} dead={_is_proc_dead(gc_kill_pid)}",
        )

    # ------------------------------------------------------------------
    # Subsystem B: remote_state.py & rayneo_notify.py
    # ------------------------------------------------------------------

    def test_05_remote_state_atomic_0600_xdg_and_cache_fallback(self) -> None:
        rs = _import_glue("remote_state")
        env_xdg = {"XDG_RUNTIME_DIR": str(self.base / "rt"), "HOME": str(self.base / "home")}
        self.assertEqual(rs.state_file_path(env=env_xdg), self.base / "rt" / "openrayneo-remote.json")
        self.assertEqual(
            rs.state_file_path(env={**env_xdg, "OPENRAYNEO_REMOTE_STATE": str(self.base / "custom.json")}),
            self.base / "custom.json",
        )
        self.assertEqual(
            rs.state_file_path(env=env_xdg, explicit=self.base / "exp.json"),
            self.base / "exp.json",
        )
        env_fb = {"HOME": str(self.base / "fb_home")}
        self.assertEqual(rs.state_file_path(env=env_fb), self.base / "fb_home" / ".cache" / "openrayneo" / "remote.json")

        # Write to XDG_RUNTIME_DIR (existing 0755 dir permissions must be preserved)
        rt_dir = self.base / "rt"
        rt_dir.mkdir(mode=0o755)
        os.chmod(rt_dir, 0o755)
        with rs.RemoteStateTracker(env=env_xdg, cwd="/work/DemoProj", mode="accept-edits", conversation_id="cid-1") as tr:
            st_file = rt_dir / "openrayneo-remote.json"
            self.assertTrue(st_file.is_file())
            self.assertEqual(stat.S_IMODE(st_file.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(rt_dir.stat().st_mode), 0o755)
            raw = json.loads(st_file.read_text(encoding="utf-8"))
            for key in ("pid", "conversation_id", "cwd", "mode", "state", "active_tool", "subagents", "updated_at", "owner_token", "boot_id", "start_ticks"):
                self.assertIn(key, raw)
            live = rs.read_remote_state(env=env_xdg)
            self.assertIsNotNone(live)
            self.assertEqual(live.conversation_id, "cid-1")
        self.assertFalse((rt_dir / "openrayneo-remote.json").exists())

        # Fallback ~/.cache/openrayneo/remote.json creates leaf dir 0700 and file 0600
        with rs.RemoteStateTracker(env=env_fb, cwd="/work/CacheProj", mode="plan") as tr_fb:
            fb_file = self.base / "fb_home" / ".cache" / "openrayneo" / "remote.json"
            self.assertTrue(fb_file.is_file())
            self.assertEqual(stat.S_IMODE(fb_file.parent.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(fb_file.stat().st_mode), 0o600)
            self.assertIsNotNone(rs.read_remote_state(env=env_fb))

    def test_06_remote_state_proc_pid_identity_staleness_and_owner_displacement(self) -> None:
        rs = _import_glue("remote_state")
        st_path = self.base / "state.json"

        # Valid live tracker
        t1 = rs.RemoteStateTracker(path=st_path, cwd="/work/P1", mode="accept-edits", state="idle")
        self.addCleanup(t1.close)
        loaded = rs.read_remote_state(path=st_path)
        self.assertIsNotNone(loaded)
        ident = rs.process_identity(os.getpid())
        self.assertIsNotNone(ident)
        self.assertEqual((loaded.boot_id, loaded.start_ticks), ident)

        # Single-owner displacement: t2 claims the file -> t1 cannot overwrite or unlink t2's file
        t2 = rs.RemoteStateTracker(path=st_path, cwd="/work/P2", mode="plan", state="thinking")
        self.addCleanup(t2.close)
        self.assertFalse(t1.update("tool", active_tool="bash"))
        self.assertTrue(t1.displaced)
        self.assertFalse(t1.close())
        self.assertTrue(st_path.exists())
        self.assertEqual(rs.read_remote_state(path=st_path).cwd, "/work/P2")
        self.assertTrue(t2.close())
        self.assertFalse(st_path.exists())

        # PID reuse (mismatched start_ticks) -> rejected
        reused = rs.RemoteState(pid=os.getpid(), cwd="/work/Reuse", state="thinking", boot_id=ident[0], start_ticks=ident[1] + 9999)
        rs.write_remote_state(reused, path=st_path, force_claim=True)
        self.assertIsNone(rs.read_remote_state(path=st_path))

        # Missing boot_id / start_ticks -> fail-closed on Linux
        no_id = rs.RemoteState(pid=os.getpid(), cwd="/work/NoId", state="thinking")
        rs.write_remote_state(no_id, path=st_path, force_claim=True)
        self.assertIsNone(rs.read_remote_state(path=st_path))

        # Zombie & dead PID -> rejected
        zproc = subprocess.Popen([sys.executable, "-c", "pass"])
        try:
            self.assertTrue(_wait_for(lambda: not rs.is_pid_alive(zproc.pid), timeout_s=3.0))
            zstate = rs.RemoteState(pid=zproc.pid, cwd="/work/Z", state="tool", boot_id=ident[0], start_ticks=ident[1])
            rs.write_remote_state(zstate, path=st_path, force_claim=True)
            self.assertIsNone(rs.read_remote_state(path=st_path))
        finally:
            zproc.wait(timeout=3.0)
        self.assertIsNone(rs.read_remote_state(path=st_path))

    def test_07_desktop_hooks_persistence_and_rayneo_notify_suppression(self) -> None:
        rs = _import_glue("remote_state")
        bridge = self._new_bridge()
        notify_py = _glue_dir() / "rayneo_notify.py"
        env = _clean_env(
            self.base,
            extra={
                "OPENRAYNEO_PRIMARY_URL": bridge.url,
                "OPENRAYNEO_TOKEN": "tok-hook",
                "OPENRAYNEO_NOTIFY_MODE": "toast",
            },
        )
        hooks_path = Path(env["XDG_RUNTIME_DIR"]) / "openrayneo-hooks.json"

        # Suppressed when OPENRAYNEO_VOICE_AGENT=1
        sup_env = {**env, "OPENRAYNEO_VOICE_AGENT": "1"}
        proc_sup = subprocess.run(
            [sys.executable, str(notify_py), "--hook", "antigravity"],
            input=json.dumps({"workspacePaths": ["/work/SupProj"], "lastUserInput": "hi"}),
            capture_output=True, text=True, env=sup_env, timeout=10,
        )
        self.assertEqual((proc_sup.returncode, proc_sup.stdout), (0, "{}"))
        time.sleep(0.15)
        self.assertFalse(hooks_path.exists())

        # Claude Notification -> status="attention", Codex Stop -> status="done"
        proc_cl = subprocess.run(
            [sys.executable, str(notify_py), "--hook", "claude"],
            input=json.dumps({"hook_event_name": "Notification", "cwd": "/work/ClaudeApp", "message": "Needs approval"}),
            capture_output=True, text=True, env=env, timeout=10,
        )
        self.assertEqual(proc_cl.returncode, 0, proc_cl.stderr)
        proc_cx = subprocess.run(
            [sys.executable, str(notify_py), "--hook", "codex"],
            input=json.dumps({"hook_event_name": "Stop", "cwd": "/work/CodexApp", "last-assistant-message": "All done"}),
            capture_output=True, text=True, env=env, timeout=10,
        )
        self.assertEqual(proc_cx.returncode, 0, proc_cx.stderr)

        # Antigravity ERROR hook returns {} immediately and persists canonical "agy" with status="error"
        t0 = time.monotonic()
        proc_ag = subprocess.run(
            [sys.executable, str(notify_py), "--hook", "antigravity"],
            input=json.dumps({"workspacePaths": ["/work/AgyApp"], "terminationReason": "ERROR", "error": "failed"}),
            capture_output=True, text=True, env=env, timeout=10,
        )
        self.assertEqual((proc_ag.returncode, proc_ag.stdout), (0, "{}"))
        self.assertLess(time.monotonic() - t0, 2.0)

        entries = _wait_for(
            lambda: (e := rs.read_desktop_hooks(path=hooks_path)) if len(rs.read_desktop_hooks(path=hooks_path)) >= 3 else None,
            timeout_s=4.0,
        )
        self.assertIsNotNone(entries)
        self.assertEqual(stat.S_IMODE(hooks_path.stat().st_mode), 0o600)
        by_key = {(e.agent, e.project): e.status for e in entries}
        self.assertEqual(by_key.get(("claude", "ClaudeApp")), "attention")
        self.assertEqual(by_key.get(("codex", "CodexApp")), "done")
        self.assertEqual(by_key.get(("agy", "AgyApp")), "error")

    # ------------------------------------------------------------------
    # Subsystem C: hud_board.py & rayneo_hud.py
    # ------------------------------------------------------------------

    def test_08_hud_board_20x5_hybrid_merge_dedup_and_cjk(self) -> None:
        hb = _import_glue("hud_board")
        rh = _import_glue("rayneo_hud")
        rs = _import_glue("remote_state")

        # Re-export parity on rayneo_hud
        self.assertIs(rh.render_agent_board, hb.render_agent_board)
        self.assertEqual((hb.GRID_WIDTH, hb.GRID_ROWS), (20, 5))

        now = datetime(2026, 12, 8, 14, 30)
        # Legacy parity
        na_grid = hb.render_agent_board(None, None, now=now)
        self.assertIn("supervisor n/a", na_grid)
        empty_grid = hb.render_agent_board([], 77, now=now)
        self.assertIn("(no active agents)", empty_grid)
        self.assertIn("BAT 77%", empty_grid.splitlines()[0])

        # Hybrid merge: voice remote working + 1 supervisor session + duplicate hook + unique error hook
        remote = rs.RemoteState(pid=os.getpid(), cwd="/work/VoiceApp", state="tool", active_tool="run_command: pytest")
        sup = [hb.AgentSession(agent="claude", pid=100, state="working", generation=1, cwd="/work/DeskApp")]
        hooks = [
            rs.DesktopHookEntry(agent="claude", project="DeskApp", status="done", summary="dup", updated_at=200.0),
            rs.DesktopHookEntry(agent="codex", project="Hook项目", status="error", summary="err", updated_at=205.0),
        ]
        grid = hb.render_agent_board(sup, 91, remote_state=remote, desktop_hooks=hooks, now=now, now_ts=210.0)
        lines = grid.splitlines()
        self.assertEqual(len(lines), 5)
        for ln in lines:
            self.assertEqual(hb.display_width(ln), 20, f"row width != 20: {ln!r}")
        self.assertTrue(lines[1].startswith("> "))
        self.assertIn("VoiceApp", lines[1])
        self.assertEqual(sum(1 for ln in lines if "DeskApp" in ln), 1, f"duplicate hook not deduped:\n{grid}")
        self.assertTrue(any(ln.startswith("! ") and "Hook" in ln for ln in lines[2:4]), f"missing error hook:\n{grid}")

        # Dedicated detail row when a spare body row is available (1 desktop row)
        grid_detail = hb.render_agent_board(sup, 91, remote_state=remote, desktop_hooks=[], now=now)
        dlines = grid_detail.splitlines()
        self.assertEqual(len(dlines), 5)
        self.assertIn("voice", dlines[1])
        self.assertIn("[run]", dlines[2])
        self.assertIn("DeskApp", dlines[3])

        # Missing supervisor (sessions=None) still renders live remote_state
        grid_nosup = hb.render_agent_board(None, 50, remote_state=remote, now=now)
        self.assertIn("VoiceApp", grid_nosup)
        self.assertNotIn("supervisor n/a", grid_nosup)

    def test_09_rayneo_hud_watch_agents_live_loopback_merge(self) -> None:
        hb = _import_glue("hud_board")
        rs = _import_glue("remote_state")
        bridge = self._new_bridge(battery=84)
        hud_py = _glue_dir() / "rayneo_hud.py"
        env = _clean_env(self.base, extra={"OPENRAYNEO_TOKEN": "tok-hud"})

        st_file = self.base / "hud_remote.json"
        hk_file = self.base / "hud_hooks.json"
        tracker = rs.RemoteStateTracker(path=st_file, cwd="/work/VoiceProj", mode="accept-edits", state="thinking")
        self.addCleanup(tracker.close)
        rs.record_desktop_hook("codex", "HookProj", "done", "ok", path=hk_file)

        sup_script = self.base / "mock_sup.py"
        sup_script.write_text("print('claude pid=42 working generation=1 cwd=/work/DeskProj')\n", encoding="utf-8")
        proc = subprocess.Popen(
            [
                sys.executable, str(hud_py),
                "--base-url", bridge.url,
                "--token", "tok-hud",
                "--watch-agents",
                "--interval", "0.1",
                "--supervisor-cmd", f"{sys.executable} {sup_script}",
                "--state-file", str(st_file),
                "--hooks-file", str(hk_file),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        self.addCleanup(lambda: proc.kill() if proc.poll() is None else None)

        frame = _wait_for(
            lambda: next(
                (f["text"] for f in bridge.caption_frames if "VoiceProj" in f.get("text", "") and "DeskProj" in f.get("text", "")),
                None,
            ),
            timeout_s=5.0,
        )
        self.assertIsNotNone(frame, f"expected merged 20x5 frame, got {bridge.caption_frames}")
        lines = frame.splitlines()
        self.assertEqual(len(lines), 5)
        for ln in lines:
            self.assertEqual(hb.display_width(ln), 20)
        self.assertIn("BAT 84%", lines[0])
        self.assertIn("voice", lines[1])

        proc.send_signal(signal.SIGTERM)
        proc.communicate(timeout=4.0)
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(any(r["path"] == "/v1/captions/stop" for r in bridge.requests))

    # ------------------------------------------------------------------
    # Subsystem D: rayneo_voice_agent.py, voice_remote_helpers.py, systemd & runbook
    # ------------------------------------------------------------------

    def test_10_voice_agent_backend_matrix_and_strict_flag_validation(self) -> None:
        va = _import_glue("rayneo_voice_agent")
        for args, expected in (
            (("auto", "agy", None), "agy-stream"),
            (("auto", "claude", None), "oneshot"),
            (("auto", "codex", None), "oneshot"),
            (("auto", "agy", "echo {prompt}"), "oneshot"),
            (("oneshot", "agy", None), "oneshot"),
            (("agy-stream", "agy", None), "agy-stream"),
        ):
            self.assertEqual(va.resolve_backend(*args), expected)

        va_py = _glue_dir() / "rayneo_voice_agent.py"
        env = _clean_env(self.base)
        bad_invocations = [
            ["--backend", "agy-stream", "--preset", "claude"],
            ["--backend", "agy-stream", "--agent-cmd", "echo hi"],
            ["--backend", "oneshot", "--mode", "plan"],
            ["--preset", "claude", "--cwd", str(self.base)],
            ["--preset", "agy", "--resume", "abc", "--continue"],
            ["--preset", "agy", "--cwd", str(self.base / "does-not-exist-xyz")],
            ["--preset", "agy", "--timeout-s", "0"],
            ["--preset", "agy", "--native-duration", "5"],
            ["--base-url", "http://192.0.2.1:8765"],
        ]
        for argv in bad_invocations:
            proc = subprocess.run(
                [sys.executable, str(va_py), *argv],
                capture_output=True, text=True, env=env, timeout=10,
            )
            self.assertEqual(proc.returncode, 2, f"expected exit 2 for {argv}, got {proc.returncode}: {proc.stderr}")

        # Env OPENRAYNEO_AGY_MODE must NOT reject --preset claude when --mode wasn't passed on CLI
        bridge = self._new_bridge()
        stop_ev, ready_ev = threading.Event(), threading.Event()
        env_with_mode = _clean_env(self.base, extra={"OPENRAYNEO_TOKEN": "tok", "OPENRAYNEO_AGY_MODE": "plan"})
        rc_box: list[int] = []

        def _run_claude_env() -> None:
            with mock.patch.dict(os.environ, env_with_mode, clear=True):
                rc_box.append(
                    va.run_voice_agent_cli(
                        ["--base-url", bridge.url, "--preset", "claude", "--no-preload", "--poll-interval-s", "0.02"],
                        recorder_factory=lambda: (lambda _s: b""),
                        transcriber_factory=lambda: (lambda _p: ""),
                        stop_event=stop_ev,
                        on_ready=ready_ev.set,
                    )
                )

        th = threading.Thread(target=_run_claude_env, daemon=True)
        th.start()
        self.addCleanup(lambda: (stop_ev.set(), th.join(timeout=5.0)))
        self.assertTrue(ready_ev.wait(5.0), "OPENRAYNEO_AGY_MODE in env must not block --preset claude startup")
        stop_ev.set()
        th.join(timeout=5.0)
        self.assertEqual(rc_box, [0])

    def test_11_voice_agent_agy_stream_default_and_oneshot_compat(self) -> None:
        va = _import_glue("rayneo_voice_agent")
        rs = _import_glue("remote_state")
        ws = self.base / "VoiceWs"
        ws.mkdir()
        st_file = self.base / "voice_state.json"

        # Case A: --preset agy defaults to agy-stream, warm reuse across 2 turns, streams tool + deltas
        plan = {
            "turns": [
                {
                    "events": [
                        {"event": "init", "init": {"conversation_id": "cid-va-1"}},
                        {
                            "event": "step_update",
                            "step_update": {
                                "step_index": 0,
                                "step_type": "tool_call",
                                "status": "running",
                                "tool_info": {"name": "read_file", "parameters": {"Path": "README.md"}},
                            },
                        },
                        {"event": "step_update", "step_update": {"step_index": 1, "step_type": "agent_response", "text_delta": "Alpha "}},
                        {"event": "step_update", "step_update": {"step_index": 1, "step_type": "agent_response", "text_delta": "Beta."}},
                        {"event": "result", "result": {"status": "SUCCESS", "response": "Alpha Beta."}},
                    ]
                },
                {
                    "events": [
                        {"event": "result", "result": {"status": "SUCCESS", "response": "Second turn done."}},
                    ]
                },
            ]
        }
        script, plan_p, log_p = _write_fake_agy(self.base, plan, "va_stream")
        bridge = self._new_bridge()
        stop_ev, ready_ev = threading.Event(), threading.Event()
        transcripts = iter(["first ask", "second ask"])
        env = _clean_env(self.base, extra={"OPENRAYNEO_TOKEN": "tok", "HOLDOUT_AGY_PLAN": str(plan_p), "HOLDOUT_AGY_LOG": str(log_p)})

        def _runner() -> None:
            with mock.patch.dict(os.environ, env, clear=True):
                va.run_voice_agent_cli(
                    [
                        "--base-url", bridge.url,
                        "--preset", "agy",
                        "--agy-cmd", f"{sys.executable} {script}",
                        "--cwd", str(ws),
                        "--state-file", str(st_file),
                        "--no-preload",
                        "--poll-interval-s", "0.02",
                    ],
                    recorder_factory=lambda: (lambda _s: b"\x10\x00" * 400),
                    transcriber_factory=lambda: (lambda _p: next(transcripts, "")),
                    stop_event=stop_ev,
                    on_ready=ready_ev.set,
                )

        th = threading.Thread(target=_runner, daemon=True)
        th.start()
        self.addCleanup(lambda: (stop_ev.set(), th.join(timeout=5.0)))
        self.assertTrue(ready_ev.wait(5.0))

        bridge.emit_wake("w1")
        self.assertTrue(_wait_for(lambda: any(r.get("final", True) is not False for r in bridge.replies()), timeout_s=5.0))
        self.assertEqual(rs.read_remote_state(path=st_file).conversation_id, "cid-va-1")
        self.assertTrue(any("Thinking..." in r["text"] for r in bridge.replies()))
        self.assertTrue(any("[read_file:" in r["text"] for r in bridge.replies()))

        bridge.emit_wake("w2")
        self.assertTrue(_wait_for(lambda: sum(1 for r in bridge.replies() if r.get("final", True) is not False) >= 2, timeout_s=5.0))
        spawns = [e for e in _read_jsonl(log_p) if e["kind"] == "spawn"]
        self.assertEqual(len(spawns), 1, "agy-stream must reuse warm process across wakes")

        stop_ev.set()
        th.join(timeout=5.0)
        self.assertFalse(st_file.exists(), "state file must be cleared on clean shutdown")

        # Case B: backwards-compatible --backend oneshot with --agent-cmd
        one_script = self.base / "oneshot_agent.py"
        one_script.write_text("import sys; print('Oneshot reply ok')\n", encoding="utf-8")
        bridge2 = self._new_bridge()
        stop2, ready2 = threading.Event(), threading.Event()
        t_iter2 = iter(["hi oneshot"])
        env2 = _clean_env(self.base, extra={"OPENRAYNEO_TOKEN": "tok"})

        def _runner2() -> None:
            with mock.patch.dict(os.environ, env2, clear=True):
                va.run_voice_agent_cli(
                    [
                        "--base-url", bridge2.url,
                        "--preset", "agy",
                        "--backend", "oneshot",
                        "--agent-cmd", f"{sys.executable} {one_script}",
                        "--no-preload",
                        "--poll-interval-s", "0.02",
                    ],
                    recorder_factory=lambda: (lambda _s: b"\x10\x00" * 400),
                    transcriber_factory=lambda: (lambda _p: next(t_iter2, "")),
                    stop_event=stop2,
                    on_ready=ready2.set,
                )

        th2 = threading.Thread(target=_runner2, daemon=True)
        th2.start()
        self.addCleanup(lambda: (stop2.set(), th2.join(timeout=5.0)))
        self.assertTrue(ready2.wait(5.0))
        bridge2.emit_wake("ow1")
        self.assertTrue(
            _wait_for(lambda: any("Oneshot reply ok" in r["text"] and r.get("final", True) is not False for r in bridge2.replies()), timeout_s=5.0)
        )
        stop2.set()
        th2.join(timeout=5.0)

    def test_12_voice_agent_zero_llm_meta_commands_and_slash_passthrough(self) -> None:
        va = _import_glue("rayneo_voice_agent")
        rs = _import_glue("remote_state")
        repo = self.base / "MetaRepo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        st_file = self.base / "meta_state.json"
        plan = {
            "turns": [
                {"events": [{"event": "init", "init": {"conversation_id": "cid-meta-1"}}, {"event": "result", "result": {"status": "SUCCESS", "response": "Turn 1."}}]},
                {"events": [{"event": "result", "result": {"status": "SUCCESS", "response": "Slash ran."}}]},
                {"events": [{"event": "init", "init": {"conversation_id": "cid-meta-2"}}, {"event": "result", "result": {"status": "SUCCESS", "response": "Fresh chat."}}]},
            ]
        }
        script, plan_p, log_p = _write_fake_agy(self.base, plan, "meta")
        bridge = self._new_bridge()
        stop_ev, ready_ev = threading.Event(), threading.Event()
        transcripts = iter(["hello", "status", "/status", "new chat", "hello fresh", "bye"])
        env = _clean_env(self.base, extra={"OPENRAYNEO_TOKEN": "tok", "HOLDOUT_AGY_PLAN": str(plan_p), "HOLDOUT_AGY_LOG": str(log_p)})

        def _runner() -> None:
            with mock.patch.dict(os.environ, env, clear=True):
                va.run_voice_agent_cli(
                    [
                        "--base-url", bridge.url,
                        "--preset", "agy",
                        "--agy-cmd", f"{sys.executable} {script}",
                        "--cwd", str(repo),
                        "--state-file", str(st_file),
                        "--no-preload",
                        "--poll-interval-s", "0.02",
                    ],
                    recorder_factory=lambda: (lambda _s: b"\x10\x00" * 400),
                    transcriber_factory=lambda: (lambda _p: next(transcripts, "")),
                    stop_event=stop_ev,
                    on_ready=ready_ev.set,
                )

        th = threading.Thread(target=_runner, daemon=True)
        th.start()
        self.addCleanup(lambda: (stop_ev.set(), th.join(timeout=5.0)))
        self.assertTrue(ready_ev.wait(5.0))

        def _final_replies() -> list[dict[str, Any]]:
            return [r for r in bridge.replies() if r.get("final", True) is not False]

        # 1. Normal LLM turn
        bridge.emit_wake("m1")
        self.assertTrue(_wait_for(lambda: len(_final_replies()) >= 1, timeout_s=5.0))

        # 2. Zero-LLM "status"
        bridge.emit_wake("m2")
        self.assertTrue(_wait_for(lambda: len(_final_replies()) >= 2, timeout_s=5.0))
        st_reply = _final_replies()[1]["text"]
        self.assertIn("MetaRepo@main", st_reply)
        self.assertIn("cid-meta-1", st_reply)
        self.assertEqual(len([e for e in _read_jsonl(log_p) if e["kind"] == "turn"]), 1)

        # 3. Slash command "/status" passes through to LLM
        bridge.emit_wake("m3")
        self.assertTrue(_wait_for(lambda: len(_final_replies()) >= 3, timeout_s=5.0))
        self.assertEqual(len([e for e in _read_jsonl(log_p) if e["kind"] == "turn"]), 2)

        # 4. Zero-LLM "new chat" resets session
        bridge.emit_wake("m4")
        self.assertTrue(_wait_for(lambda: len(_final_replies()) >= 4, timeout_s=5.0))
        self.assertIn("Started new chat", _final_replies()[3]["text"])
        self.assertEqual(len([e for e in _read_jsonl(log_p) if e["kind"] == "turn"]), 2)
        self.assertEqual(rs.read_remote_state(path=st_file).conversation_id, "")

        # 5. Next turn spawns fresh child without --resume cid-meta-1
        bridge.emit_wake("m5")
        self.assertTrue(_wait_for(lambda: len(_final_replies()) >= 5, timeout_s=5.0))
        spawns = [e for e in _read_jsonl(log_p) if e["kind"] == "spawn"]
        self.assertEqual(len(spawns), 2)
        self.assertNotIn("--resume", spawns[1]["argv"])

        # 6. Voice dismiss "bye" calls /v1/assistant/native/exit with zero LLM calls
        turns_before_bye = len([e for e in _read_jsonl(log_p) if e["kind"] == "turn"])
        bridge.emit_wake("m6")
        self.assertTrue(_wait_for(lambda: len(bridge.exits()) >= 1, timeout_s=5.0))
        self.assertEqual(len([e for e in _read_jsonl(log_p) if e["kind"] == "turn"]), turns_before_bye)

        stop_ev.set()
        th.join(timeout=5.0)

    def test_13_voice_agent_live_status_overlay_and_cancel_meta_command(self) -> None:
        va = _import_glue("rayneo_voice_agent")
        ws = self.base / "OverlayWs"
        ws.mkdir()
        gate1, sig1 = self.base / "gate1.go", self.base / "sig1.txt"
        gate2, sig2 = self.base / "gate2.go", self.base / "sig2.txt"
        st_file = self.base / "ov_state.json"

        plan = {
            "turns": [
                {
                    "events": [
                        {"event": "init", "init": {"conversation_id": "cid-ov-1"}},
                        {
                            "event": "step_update",
                            "step_update": {
                                "step_index": 0,
                                "step_type": "tool_call",
                                "status": "running",
                                "tool_info": {"name": "run_command", "parameters": {"CommandLine": "cargo test"}},
                            },
                        },
                        {"_wait_file": str(gate1), "_signal_file": str(sig1)},
                        {"event": "result", "result": {"status": "SUCCESS", "response": "Long job finished."}},
                    ]
                },
                {
                    "events": [
                        {
                            "event": "step_update",
                            "step_update": {
                                "step_index": 1,
                                "step_type": "tool_call",
                                "status": "running",
                                "tool_info": {"name": "run_command", "parameters": {"CommandLine": "sleep 60"}},
                            },
                        },
                        {"_wait_file": str(gate2), "_signal_file": str(sig2)},
                    ]
                },
            ]
        }
        script, plan_p, log_p = _write_fake_agy(self.base, plan, "overlay")
        bridge = self._new_bridge()
        stop_ev, ready_ev = threading.Event(), threading.Event()
        transcripts = iter(["run long job", "status", "run second job", "cancel"])
        env = _clean_env(self.base, extra={"OPENRAYNEO_TOKEN": "tok", "HOLDOUT_AGY_PLAN": str(plan_p), "HOLDOUT_AGY_LOG": str(log_p)})

        def _runner() -> None:
            with mock.patch.dict(os.environ, env, clear=True):
                va.run_voice_agent_cli(
                    [
                        "--base-url", bridge.url,
                        "--preset", "agy",
                        "--agy-cmd", f"{sys.executable} {script}",
                        "--cwd", str(ws),
                        "--state-file", str(st_file),
                        "--no-preload",
                        "--poll-interval-s", "0.02",
                    ],
                    recorder_factory=lambda: (lambda _s: b"\x10\x00" * 400),
                    transcriber_factory=lambda: (lambda _p: next(transcripts, "")),
                    stop_event=stop_ev,
                    on_ready=ready_ev.set,
                )

        th = threading.Thread(target=_runner, daemon=True)
        th.start()
        self.addCleanup(lambda: (stop_ev.set(), th.join(timeout=5.0)))
        self.assertTrue(ready_ev.wait(5.0))

        # Start turn 1 and wait until it is inside active tool execution
        bridge.emit_wake("ov1")
        self.assertTrue(_wait_for(sig1.exists, timeout_s=5.0))
        agy_pid = int(sig1.read_text(encoding="utf-8").strip())

        # Non-destructive overlay "status" wake during active inference
        bridge.emit_wake("ov2")
        status_rep = _wait_for(
            lambda: next((r for r in bridge.replies() if r.get("wakeID") == "ov2" and r.get("final", True) is not False), None),
            timeout_s=5.0,
        )
        self.assertIsNotNone(status_rep)
        self.assertIn("cid-ov-1", status_rep["text"])
        self.assertIn("run_command", status_rep["text"])
        self.assertFalse(_is_proc_dead(agy_pid), "live status overlay must NOT kill running agy turn")

        # Release gate 1 -> original process stays alive and ready for turn 2
        gate1.write_text("go", encoding="utf-8")
        rs = _import_glue("remote_state")
        self.assertTrue(_wait_for(lambda: (s := rs.read_remote_state(path=st_file)) is not None and s.state == "idle", timeout_s=5.0))

        # Turn 2 cancelled by spoken "cancel" overlay wake
        bridge.emit_wake("ov3")
        self.assertTrue(_wait_for(sig2.exists, timeout_s=5.0))
        bridge.emit_wake("ov4")
        cancel_rep = _wait_for(
            lambda: next((r for r in bridge.replies() if r.get("wakeID") == "ov4" and r.get("final", True) is not False), None),
            timeout_s=5.0,
        )
        self.assertIsNotNone(cancel_rep)
        self.assertIn("Cancelled", cancel_rep["text"])
        self.assertTrue(_wait_for(lambda: _is_proc_dead(agy_pid), timeout_s=3.5))

        stop_ev.set()
        th.join(timeout=5.0)

    def test_14_voice_agent_0x13_captions_takeover_detachment_all_phases(self) -> None:
        va = _import_glue("rayneo_voice_agent")

        for phase in ("starting", "layout", "settling", "active", "idle"):
            bridge = self._new_bridge()
            client = va.VoiceBridgeClient(bridge.url, "tok")
            started_ev = threading.Event()
            release_ev = threading.Event()
            cancelled_box: list[bool] = []
            finished_ev = threading.Event()

            def _responder(prompt: str, cancel_event: threading.Event) -> str:
                started_ev.set()
                while not release_ev.is_set():
                    if cancel_event.is_set():
                        cancelled_box.append(True)
                        raise va.TurnCancelledError("cancelled")
                    time.sleep(0.01)
                finished_ev.set()
                return "Completed in background."

            agent = va.VoiceAgent(
                client,
                recorder=lambda _s: b"\x10\x00" * 200,
                transcriber=lambda _p: "long task",
                responder=_responder,
                enable_meta_commands=True,
                show_thinking=True,
                stream_replies=True,
            )
            self.addCleanup(lambda a=agent: a.stop(wait=True, timeout=3.0))

            bridge.emit_wake(f"w-{phase}")
            self.assertTrue(agent.start_turn({"wakeID": f"w-{phase}", "kind": "wake"}))
            self.assertTrue(started_ev.wait(3.0))

            with bridge.lock:
                bridge.captions_state = {"active": phase == "active", "phase": phase, "sid": "hud-1" if phase != "idle" else None}
            agent.sync_snapshot({"active": False, "wakeID": None})

            if phase in ("starting", "layout", "settling", "active"):
                time.sleep(0.08)
                self.assertFalse(cancelled_box, f"0x13 phase={phase!r} must detach without cancelling agy")
                replies_before = len(bridge.replies())
                release_ev.set()
                self.assertTrue(finished_ev.wait(3.0), f"detached turn did not finish for phase={phase!r}")
                agent.wait(timeout=3.0)
                self.assertEqual(
                    len(bridge.replies()), replies_before,
                    f"detached turn must suppress 0x0d replies during phase={phase!r}",
                )
            else:
                self.assertTrue(_wait_for(lambda: bool(cancelled_box), timeout_s=3.0), "idle captions must cancel turn")
                release_ev.set()
                agent.wait(timeout=3.0)

    def test_15_systemd_unit_and_runbook_contracts(self) -> None:
        unit_path = _repo_root() / "linux" / "systemd" / "openrayneo-voice-agent.service"
        self.assertTrue(unit_path.is_file())
        unit = unit_path.read_text(encoding="utf-8")
        for required in (
            "agy_session",
            "remote_state",
            "voice_remote_helpers",
            "rayneo_voice_agent",
            "dictate_backends",
            "rayneo_dictate",
            "voice_agent_responder",
            "WorkingDirectory=%h",
            "Environment=OPENRAYNEO_AGY_CWD=%h",
            "--preset agy --backend agy-stream --mode accept-edits",
        ):
            self.assertIn(required, unit, f"systemd unit missing {required!r}")
        home_refs = set(re.findall(r"/home/[^:\s/]+", unit))
        self.assertTrue(home_refs <= {"/home/linuxbrew"}, f"non-portable home path in systemd unit: {home_refs}")

        runbook = (_repo_root() / "docs" / "runbook.md").read_text(encoding="utf-8")
        for token in ("agy-stream", "OPENRAYNEO_VOICE_AGENT=1", "agy -r", "OPENRAYNEO_AGY_CWD", "remote_state", "hud_board"):
            self.assertIn(token, runbook, f"docs/runbook.md missing {token!r}")

    # ------------------------------------------------------------------
    # Subsystem E: Engineering gates (LOC cap, Py3.9 stdlib, no leaks, offline Rust+clippy+E2E)
    # ------------------------------------------------------------------

    def test_16_engineering_gate_loc_cap_py39_stdlib_and_no_personal_data(self) -> None:
        linux_dir = _repo_root() / "linux"
        oversized: list[tuple[str, int]] = []
        for path in sorted(linux_dir.rglob("*")):
            if not path.is_file() or path.suffix not in (".rs", ".py"):
                continue
            rel_parts = path.relative_to(linux_dir).parts
            if "target" in rel_parts or "__pycache__" in rel_parts:
                continue
            loc = len(path.read_text(encoding="utf-8").splitlines())
            if loc > 600:
                oversized.append((str(path.relative_to(_repo_root())), loc))
        self.assertEqual(oversized, [], f"files exceeding 600 LOC cap: {oversized}")

        glue = _glue_dir()
        prod_py = sorted(p for p in glue.glob("*.py") if p.is_file())
        self.assertGreaterEqual(len(prod_py), 11, f"expected Component 3 modules under {glue}")
        local_mods = {p.stem for p in prod_py}
        stdlib = sys.stdlib_module_names
        bad_imports: list[tuple[str, int, str]] = []
        bad_bitor: list[tuple[str, int]] = []
        type_names = {
            "str", "int", "float", "bool", "bytes", "dict", "list", "tuple", "set", "frozenset",
            "object", "Any", "Path", "Mapping", "Sequence", "Callable", "Iterable", "Iterator",
        }
        def _looks_like_type_union(bitor: ast.BinOp) -> bool:
            for side in (bitor.left, bitor.right):
                if isinstance(side, ast.Constant) and side.value is None:
                    return True
                if isinstance(side, ast.Subscript):
                    return True
                if isinstance(side, ast.Name) and side.id in type_names:
                    return True
            return False

        for py in prod_py:
            src = py.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(py), feature_version=(3, 9))
            for node in tree.body:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        if top not in stdlib and top not in local_mods:
                            bad_imports.append((py.name, node.lineno, top))
                elif isinstance(node, ast.ImportFrom):
                    top = (node.module or "").split(".")[0]
                    if top and top not in stdlib and top not in local_mods:
                        bad_imports.append((py.name, node.lineno, top))
                elif not (isinstance(node, ast.If) and isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING") and not isinstance(
                    node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                ):
                    if any(isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.BitOr) and _looks_like_type_union(sub) for sub in ast.walk(node)):
                        bad_bitor.append((py.name, node.lineno))
        self.assertEqual(bad_imports, [], f"non-stdlib top-level imports in desktop-glue: {bad_imports}")
        self.assertEqual(bad_bitor, [], f"Python 3.9 incompatible module-level '|' unions: {bad_bitor}")

        # No personal home paths (other than /home/linuxbrew) or personal MACs in production glue/systemd/runbook
        mac_re = re.compile(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}")
        user_path_re = re.compile(r"(?:/home/[A-Za-z0-9._-]+|/Users/[A-Za-z0-9._-]+)")
        scan_files = [*prod_py, *sorted((linux_dir / "systemd").glob("*.service")), _repo_root() / "docs" / "runbook.md"]
        leaks: list[tuple[str, str]] = []
        for f in scan_files:
            txt = f.read_text(encoding="utf-8")
            for hit in user_path_re.findall(txt):
                if hit != "/home/linuxbrew":
                    leaks.append((str(f.relative_to(_repo_root())), hit))
            for hit in mac_re.findall(txt):
                leaks.append((str(f.relative_to(_repo_root())), hit))
        self.assertEqual(leaks, [], f"personal path/MAC leaks detected: {leaks}")

    def test_17_engineering_gate_rust_offline_test_clippy_and_e2e_coverage(self) -> None:
        import pwd

        try:
            real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
        except (KeyError, AttributeError):
            real_home = Path.home()
        env = dict(os.environ)
        cargo_home = Path(env.get("CARGO_HOME") or (real_home / ".cargo"))
        rustup_home = Path(env.get("RUSTUP_HOME") or (real_home / ".rustup"))
        parts = [p for p in env.get("PATH", "/usr/bin:/bin").split(os.pathsep) if p]
        for prefix in ("/home/linuxbrew/.linuxbrew/bin", str(cargo_home / "bin")):
            if Path(prefix).is_dir() and prefix not in parts:
                parts.insert(0, prefix)
        env["PATH"] = os.pathsep.join(parts)
        env.setdefault("CARGO_HOME", str(cargo_home))
        env.setdefault("RUSTUP_HOME", str(rustup_home))

        tests_dir = _repo_root() / "linux" / "tests"
        e2e_hits = [
            p.name
            for p in sorted(tests_dir.glob("*.rs"))
            if any(tok in p.read_text(encoding="utf-8") for tok in ("agy-stream", "openrayneo-remote.json", "agy_session"))
        ]
        self.assertTrue(e2e_hits, f"expected Rust<->Python Component 3 loopback E2E test under {tests_dir}")

        clippy = subprocess.run(
            ["cargo", "clippy", "--manifest-path", "linux/Cargo.toml", "--offline", "--all-targets", "--", "-D", "warnings"],
            cwd=str(_repo_root()), env=env, capture_output=True, text=True, timeout=240, check=False,
        )
        self.assertEqual(clippy.returncode, 0, f"cargo clippy failed:\n{clippy.stdout}\n{clippy.stderr}")

        ctest = subprocess.run(
            ["cargo", "test", "--manifest-path", "linux/Cargo.toml", "--offline", "--all-targets"],
            cwd=str(_repo_root()), env=env, capture_output=True, text=True, timeout=240, check=False,
        )
        self.assertEqual(ctest.returncode, 0, f"cargo test failed:\n{ctest.stdout}\n{ctest.stderr}")


if __name__ == "__main__":
    unittest.main()
