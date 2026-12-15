"""basalt-endpoint: lazily starts the Basalt engine
so picking the model in the picker and chatting is all it takes.

Same lifecycle as lora-endpoint, adapted to Basalt's shape:
- Lazy start: the engine spawns on the FIRST API request whose model name or
  base_url matches. The pre_api_request hook blocks up to ~28s while it comes
  up; a cold load takes minutes (model pack + n-gram table), so the first
  message may queue inside Basalt or fail once — the load continues in the
  background and the next message is served.
- Two spawn paths (v1.1):
  1. PRIMARY — the gateway's process registry (`spawn_local`, the same path
     `terminal(background=true)` uses): headless (windows_hide_flags =
     CREATE_NO_WINDOW only, NO DETACHED_PROCESS) and its output streams to
     the desktop app's built-in terminal pane as a read-only tab
     (agent.terminal.output, routed by session key). KNOWN TRADEOFF: the
     server's stdout is a pipe owned by the gateway — a gateway restart
     breaks it and Basalt exits; the next message re-spawns it (cold load).
  2. FALLBACK — plain hidden Popen via start-basalt.bat when the registry is
     unavailable (import/signature change after an update) or disabled via
     the `desktop_tab` setting: stdout -> logs/basalt-endpoint.log, no app
     tab, but Basalt SURVIVES a gateway restart (file handles, no pipe).
  The stray-terminal bug this fixes: DETACHED_PROCESS forced a fresh console
  allocation, which Windows hands to Windows Terminal WITH A WINDOW. Never
  add DETACHED_PROCESS back; CREATE_NO_WINDOW alone inherits the gateway's
  hidden console (the registry's proven pattern).
- VRAM guard: Basalt needs the WHOLE GPU. Before spawning, free VRAM on
  the configured GPU is checked; when the llama.cpp stack is resident the
  spawn is refused with a clear /basalt status instead of a doomed abort.
- Tree stop: basalt.exe (launcher) -> python -> python (port) -> basalt.exe
  (engine) is one process tree; stopping uses taskkill /F /T so no layer
  survives (the registry's bash/cmd wrappers then exit on their own and the
  app tab closes). Orphans (a manually started bat) are adopted via the port
  and reclaimed the same way.
- Idle reclaim: after idle_timeout_minutes without a request the engine stops,
  releasing VRAM for the llama.cpp stack. /basalt start pins (no auto-stop).
- Crash recovery: a crash while active is re-spawned; a fast fail (VRAM
  abort, bad config) backs off for crash_backoff_seconds to avoid loop-thrash.
- /basalt in chat: status. /basalt start: spawn now AND pin. /basalt stop
  (v1.2): stop the engine and suppress the watchdog — but a fresh request
  RE-ARMS auto-start and spawns again, so "stop, then just message it" works.
- v1.3: (a) the spawned chain is bound to a KILL_ON_JOB_CLOSE Windows job
  whose handle lives in the gateway — quitting/crashing/restarting the app
  terminates Basalt and frees the GPU (both spawn paths); (b) the registry
  session's command is renamed to "Basalt engine (<model alias>) —
  auto-managed..." so the composer's background-task row and the terminal tab
  are self-explanatory; (c) the spawn carries the requesting task_id for
  process_manage visibility; (d) post-spawn probes log the registry output
  buffer at +15s/+60s — evidence for the app terminal tab's log stream.
- v1.4: app-quit coverage. Verified live that quitting the Hermes app does
  NOT kill the gateway (it launches detached → an app quit orphans it and a
  reopen reconnects to the same process), so the kill job alone cannot cover
  "quit app → free the GPU". The plugin now arms an in-gateway monitor when
  the desktop app was running at spawn time: Hermes.exe probed every 10s;
  two consecutive misses (~20s) stop the engine with v1.2 re-arm semantics
  (next message cold-spawns it). Headless/Conduit-only spawns never arm it.
- v1.5: `kill_on_app_quit` setting (default on) — toggles the v1.4 app-quit
  monitor. Off = the engine survives app quits (the gateway-death kill job
  still applies). An armed monitor also stands down if the option is turned
  off mid-flight.
- v1.6: the registry spawn is FULLY DETACHED from chat sessions (no
  session_key, no task_id): the composer's background-task box and the
  terminal-pane tab share one data source and cannot be separated without an
  app change, so the engine no longer clutters the task box. Ownership empty
  => process_manage lets any conversation inspect/stop it; logs live in the
  registry buffer (probes log them) and engine.log. The companion desktop
  plugin `engine-status` (~/.hermes/desktop-plugins/engine-status/) shows the
  serving engine as a statusbar chip instead.
- v1.7: RE-ATTACHED. The desktop app built 2026-12-12 ships the
  `task_box_hidden` row filter (upstream PR #168658), so the spawn carries
  session_key + task_id + task_box_hidden=True again: the engine gets its
  terminal-pane tab + live log stream in the requesting chat session while
  the composer's background-task row stays filtered out. A TypeError
  fallback drops the kwarg on older gateways (row returns, tab still works).
  The statusbar chip click (revealPane('terminal')) lands on the engine tab.
- v1.8: (a) every console-subsystem helper call (tasklist/nvidia-smi/netstat/
  taskkill) now passes CREATE_NO_WINDOW explicitly — the watchdog also runs
  inside companion host processes (e.g. a dashboard) that are spawned
  DETACHED (console-less), and a flagless child there allocated a fresh
  console per ~15 s tick while the engine was down: a Windows Terminal
  window flashing every tick. (b) idle auto-stop now fires only in the
  process that owns (or pinned) the engine — a second instance (which never
  sees request activity) was killing the live engine on its own stale idle
  clock.
- v1.9: /basalt status reports the engine's live vision state (basalt's
  /health `images` field) and warns when basalt_config.json and the running
  engine disagree — vision applies at engine start, so a mismatch means
  "restart to apply". The config file stays the single source of truth (the
  plugin only reads it); no vision knob and no config rewriting, by design.
- v1.10: session-attribution fallback for the lazy spawn. A trigger without
  a session (auxiliary/vision auto-detect requests, recovery outside request
  context) used to hand the registry an empty session_key — and the desktop's
  per-session process.list never surfaces a keyless process, so the engine's
  terminal-pane tab + live log stream silently did not exist. The spawn now
  falls back to the ambient gateway session (the HERMES_SESSION_ID bridge in
  gateway.session_context — the same value the registry attributes as
  parent_session_id) when no recorded request session exists.
- v1.11: ordering-bug fix for v1.10 — the resolution block's first line
  called the session-env getter before its import (NameError), killing
  lazy-spawn on every engine-down request. The first line now reads the
  recorded request-session state; the ambient fallback stays import-guarded
  inside the if-block. Verified with a stubbed spawn unit test.
- v1.12: task_box_hidden kwarg dropped — the desktop row-hide consumer and
  the gateway plumbing were reverted (PR #168658 re-scoped to the multi-GPU
  statusbar), so engine rows stay visible. The spawn passes session_key /
  task_id only (ownership + terminal-tab routing unchanged); the v1.7
  TypeError fallback built for the kwarg is removed with it.
"""

import csv
import ctypes
import json
import os
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from ctypes import wintypes
from pathlib import Path

# Internal timing budgets (not user-configurable).
WATCHDOG_INTERVAL = 15.0        # seconds between watchdog ticks
MIN_RESPAWN_SECONDS = 60.0      # min gap between spawn attempts
FAST_FAIL_SECONDS = 120.0       # a proc dying this fast after spawn = fast fail
CRASH_BACKOFF_SECONDS = 600.0   # wait after a fast fail before re-spawning
PORT_GRACE_SECONDS = 180.0      # proc alive, port not open yet: still starting
HOOK_WAIT_SECONDS = 28.0        # bounded wait inside pre_api_request (30s cap)

DEFAULTS = {
    "model_name": "qwen4-basalt",
    "port": 18440,
    "basalt_dir": str(Path.home() / "basalt"),
    "bat": "start-basalt.bat",
    "idle_timeout_minutes": 30,
    "min_free_vram_mib": 25000,
    "gpu_index": 0,
    "desktop_tab": True,
    "kill_on_app_quit": True,
}

_CFG = dict(DEFAULTS)  # refreshed by register() from the plugin's settings

_state = {
    "proc": None,             # Popen of the cmd wrapper WE spawned (fallback path)
    "proc_start": 0.0,
    "logf": None,
    "reg_session": None,      # ProcessSession from spawn_local (primary path)
    "last_session_key": "",   # session_key of the last request that targeted us
    "last_task_id": "",       # task_id of that request (ownership metadata)
    "last_spawn": 0.0,
    "up_since": None,
    "last_activity": 0.0,     # last request for this endpoint
    "stop_requested": False,
    "pinned": False,          # /basalt start: suppress auto-stop
    "fast_fails": 0,
    "fast_fails_counted_for": None,
    "last_error": None,
}
_lock = threading.Lock()
_thread = None


def _home() -> Path:
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:  # noqa: BLE001
        return Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))


def _as_int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _load_config(ctx) -> dict:
    """Read settings through ctx.get_config, falling back to DEFAULTS.
    Never raises: a broken setting degrades to the default value."""
    cfg = dict(DEFAULTS)
    try:
        for key in ("model_name", "basalt_dir", "bat"):
            val = ctx.get_config(key, DEFAULTS[key])
            cfg[key] = str(val).strip() if val else DEFAULTS[key]
        cfg["port"] = _as_int(ctx.get_config("port", DEFAULTS["port"]), DEFAULTS["port"])
        cfg["gpu_index"] = _as_int(ctx.get_config("gpu_index", DEFAULTS["gpu_index"]),
                                   DEFAULTS["gpu_index"])
        idle = _as_int(ctx.get_config("idle_timeout_minutes", DEFAULTS["idle_timeout_minutes"]),
                       DEFAULTS["idle_timeout_minutes"])
        cfg["idle_timeout_minutes"] = max(1, idle)
        vram = _as_int(ctx.get_config("min_free_vram_mib", DEFAULTS["min_free_vram_mib"]),
                       DEFAULTS["min_free_vram_mib"])
        cfg["min_free_vram_mib"] = max(0, vram)
        tab = ctx.get_config("desktop_tab", DEFAULTS["desktop_tab"])
        cfg["desktop_tab"] = True if tab is None else bool(tab)
        koq = ctx.get_config("kill_on_app_quit", DEFAULTS["kill_on_app_quit"])
        cfg["kill_on_app_quit"] = True if koq is None else bool(koq)
    except Exception:  # noqa: BLE001
        return dict(DEFAULTS)
    return cfg


def _bat_path() -> Path:
    return Path(_CFG["basalt_dir"]) / _CFG["bat"]


def _probe_host() -> str:
    return "127.0.0.1"


def _port_open() -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(1.0)
            return s.connect_ex((_probe_host(), _CFG["port"])) == 0
    except OSError:
        return False


def _health():
    """GET /health; the parsed body on ANY http response (200 or 503), else None.

    Basalt answers /health while loading (progress fields), and may answer
    503 with a JSON body depending on its health_loading setting — both are
    informative, so HTTPError bodies are parsed too.
    """
    url = f"http://{_probe_host()}:{_CFG['port']}/health"
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001
            return {"_http": e.code}
    except Exception:  # noqa: BLE001
        return None


def _ready() -> bool:
    """True when the engine is actually serving (weights + n-gram table loaded).

    The port opens BEFORE the load finishes, so port checks alone would call
    the endpoint "up" mid-load and the first request would queue or 503.
    """
    h = _health()
    return bool(h) and h.get("loaded") is True and not h.get("loading", False)


def _loading_progress() -> str:
    h = _health()
    if not h:
        return ""
    pct = h.get("percent")
    if h.get("loading") and pct is not None:
        try:
            return f" ({float(pct) * 100:.0f}%)" if float(pct) <= 1.0 else f" ({pct}%)"
        except (TypeError, ValueError):
            return f" ({pct})"
    return ""


def _basalt_pids():
    """PIDs of all running basalt.exe processes (launcher and engine)."""
    try:
        # Every console-subsystem helper below carries CREATE_NO_WINDOW
        # explicitly: the plugin's watchdog runs inside every process that
        # loads it, and a companion host process (e.g. a dashboard) may be
        # spawned DETACHED — console-less. A console child without the flag
        # there gets a fresh console allocation, which Windows hands to
        # Windows Terminal WITH A WINDOW (the stray-flash bug: a tasklist
        # window flashing every watchdog tick while the engine is down).
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq basalt.exe", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=15,
            creationflags=0x08000000 if os.name == "nt" else 0).stdout
        pids = []
        for line in out.splitlines():
            try:
                parts = next(csv.reader([line]))
            except Exception:  # noqa: BLE001
                continue
            if len(parts) >= 2 and parts[0].lower() == "basalt.exe":
                try:
                    pids.append(int(parts[1]))
                except ValueError:
                    continue
        return pids
    except Exception:  # noqa: BLE001
        return []


def _vram_free_mib():
    """Free VRAM (MiB) on the configured GPU; None when it cannot be read."""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits",
             "-i", str(_CFG["gpu_index"])],
            capture_output=True, text=True, timeout=15,
            creationflags=0x08000000 if os.name == "nt" else 0).stdout
        return int(out.strip().splitlines()[0].strip())
    except Exception:  # noqa: BLE001
        return None


def _pid_on_port():
    try:
        out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                             timeout=10,
                             creationflags=0x08000000 if os.name == "nt" else 0).stdout
        for line in out.splitlines():
            parts = line.split()
            if (len(parts) >= 5 and parts[1].endswith(f":{_CFG['port']}")
                    and parts[3] == "LISTENING"):
                return int(parts[4])
    except Exception:  # noqa: BLE001
        pass
    return None


def _taskkill_basalt_tree() -> None:
    """Kill the whole Basalt process tree; fall back to the port owner."""
    try:
        subprocess.run(["taskkill", "/F", "/T", "/IM", "basalt.exe"],
                       capture_output=True, timeout=20,
                       creationflags=0x08000000 if os.name == "nt" else 0)
    except Exception:  # noqa: BLE001
        pass
    time.sleep(1.0)
    if _port_open():
        pid = _pid_on_port()
        if pid:
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                               capture_output=True, timeout=20,
                               creationflags=0x08000000 if os.name == "nt" else 0)
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------------------
# v1.3: die-with-gateway job object + chain binding + output probe
# ---------------------------------------------------------------------------
# The registry spawn detaches (persist_on_release), so nothing on the gateway
# side kills Basalt when the app quits. A KILL_ON_JOB_CLOSE Windows job whose
# handle lives in THIS process fixes that: gateway exit (app quit / crash /
# restart) closes the handle and the OS terminates every bound Basalt-chain
# process, freeing the GPU and the model-pack RAM. Nested jobs are fine on
# Win8+ (Basalt's own launcher job stays independent of ours).

JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_job_handle = None
_job_lock = threading.Lock()


def _log_line(text: str) -> None:
    try:
        log = _home() / "logs" / "basalt-endpoint.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "ab") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {text}\n".encode())
    except Exception:  # noqa: BLE001
        pass


class _IoCounters(ctypes.Structure):
    _fields_ = [("ReadOperationCount", ctypes.c_ulonglong),
                ("WriteOperationCount", ctypes.c_ulonglong),
                ("OtherOperationCount", ctypes.c_ulonglong),
                ("ReadTransferCount", ctypes.c_ulonglong),
                ("WriteTransferCount", ctypes.c_ulonglong),
                ("OtherTransferCount", ctypes.c_ulonglong)]


class _BasicLimitInformation(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class _ExtendedLimitInformation(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _BasicLimitInformation),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


def _ensure_kill_job():
    """The gateway-lifetime KILL_ON_JOB_CLOSE job handle (0 when unavailable)."""
    global _job_handle
    if os.name != "nt":
        return None
    with _job_lock:
        if _job_handle:
            return _job_handle
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            k32.CreateJobObjectW.restype = ctypes.c_void_p
            job = k32.CreateJobObjectW(None, None)
            if not job:
                return None
            info = _ExtendedLimitInformation()
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            # 9 = JobObjectExtendedLimitInformation
            ok = k32.SetInformationJobObject(
                ctypes.c_void_p(job), 9, ctypes.byref(info), ctypes.sizeof(info))
            if not ok:
                k32.CloseHandle(ctypes.c_void_p(job))
                return None
            _job_handle = job  # never closed before process exit, by design
            _log_line(f"kill-on-close job created (handle {job})")
            return job
        except Exception as e:  # noqa: BLE001
            _log_line(f"kill-job creation failed: {e}")
            return None


def _assign_pid_to_job(pid) -> bool:
    job = _ensure_kill_job()
    if not job or not pid or int(pid) <= 4:
        return False
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        # PROCESS_SET_QUOTA (0x0100) | PROCESS_TERMINATE (0x0001)
        h = k32.OpenProcess(0x0100 | 0x0001, False, int(pid))
        if not h:
            return False
        try:
            return bool(k32.AssignProcessToJobObject(ctypes.c_void_p(job), h))
        finally:
            k32.CloseHandle(h)
    except Exception:  # noqa: BLE001
        return False


_CHAIN_SCAN_PS = (
    "Get-CimInstance Win32_Process | Where-Object { "
    "$_.Name -in @('basalt.exe','cmd.exe','python.exe') -and "
    "$_.CommandLine -match 'start-basalt|serve\\.server|basalt\\.exe' } | "
    "Select-Object -ExpandProperty ProcessId"
)


def _bind_chain_worker() -> None:
    """For ~30s after a spawn, bind every Basalt-chain process to the kill job.
    Children of job members join automatically at creation; this only covers the
    race where they were created before the first assignment landed."""
    assigned = set()
    deadline = time.time() + 30.0
    while time.time() < deadline:
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command", _CHAIN_SCAN_PS],
                capture_output=True, text=True, timeout=20,
                creationflags=0x08000000 if os.name == "nt" else 0).stdout
            pids = [int(tok) for tok in out.split() if tok.strip().isdigit()]
            fresh = [p for p in pids if p not in assigned]
            if fresh:
                ok = [p for p in fresh if _assign_pid_to_job(p)]
                assigned.update(fresh)
                if ok:
                    _log_line(f"kill job: bound chain pids {ok}")
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1.5)


def _bind_and_watch(proc_pid) -> None:
    bound = _assign_pid_to_job(proc_pid) if proc_pid else False
    _log_line(f"kill-job bind pid={proc_pid}: {bound}")
    threading.Thread(target=_bind_chain_worker, daemon=True,
                     name="basalt-killjob-scan").start()


# --- v1.4: die with the DESKTOP APP, not just with the gateway -------------
# Verified live 2026-12-12: quitting the Hermes app does NOT kill the gateway
# (it launches detached/breakaway, so an app quit orphans it and a reopen
# reconnects to the same process). The kill job covers gateway death, but the
# app-quit case needs the app PROCESS watched. This monitor is armed only when
# the desktop app was running at spawn time, so headless/Conduit-only usage is
# never affected.

_app_monitor_thread = None
_app_monitor_lock = threading.Lock()


def _desktop_app_present() -> bool:
    """True while the Hermes desktop app process (Hermes.exe) exists.
    Fails OPEN: a probe error must never kill the engine."""
    if os.name != "nt":
        return False
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq Hermes.exe", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=15,
            creationflags=0x08000000).stdout
        for line in out.splitlines():
            try:
                parts = next(csv.reader([line]))
            except Exception:  # noqa: BLE001
                continue
            if len(parts) >= 2 and parts[0].lower() == "hermes.exe":
                return True
        return False
    except Exception:  # noqa: BLE001
        return True


def _app_monitor_worker() -> None:
    """Stop the engine once the desktop app has been gone for two consecutive
    probes (~20s, so an app restart mid-check doesn't trip it). The stop uses
    the v1.2 semantics: kill the tree, suppress the watchdog, and the next
    message to the model re-arms auto-start and cold-spawns it again."""
    misses = 0
    while True:
        time.sleep(10.0)
        try:
            if not _CFG.get("kill_on_app_quit", True):
                return  # the option was turned off mid-flight: stand down
            if _desktop_app_present():
                misses = 0
                continue
            misses += 1
            if misses < 2:
                continue
            _log_line("desktop app absent (2 probes) -> stopping basalt so the quit frees the GPU")
            _stop_server()
            with _lock:
                _state["stop_requested"] = True  # no watchdog respawn; hook re-arms on next request
            return
        except Exception:  # noqa: BLE001
            return  # the monitor must never crash-loop; worst case the job path still covers gateway death


def _ensure_app_monitor() -> None:
    global _app_monitor_thread
    if os.name != "nt":
        return
    if not _CFG.get("kill_on_app_quit", True):
        return  # option off: app quit leaves the engine up
    if not _desktop_app_present():
        return  # headless: nothing to monitor
    with _app_monitor_lock:
        t = _app_monitor_thread
        if t is not None and t.is_alive():
            return
        _app_monitor_thread = threading.Thread(
            target=_app_monitor_worker, daemon=True, name="basalt-app-monitor")
        _app_monitor_thread.start()
        _log_line("app monitor armed (desktop app present at spawn)")


def _output_probe_once(session, delay: int) -> None:
    try:
        buf = getattr(session, "output_buffer", "") or ""
        _log_line(f"output probe +{delay}s: buffer={len(buf)} chars; tail={buf[-160:]!r}")
    except Exception as e:  # noqa: BLE001
        _log_line(f"output probe +{delay}s failed: {e}")


def _output_probe_worker(session) -> None:
    """Evidence for the app terminal tab: sample the registry's rolling output
    buffer shortly after and well after the spawn (does the server log flow?)."""
    time.sleep(15)
    _output_probe_once(session, 15)
    time.sleep(45)
    _output_probe_once(session, 60)


def _registry_spawn():
    """Spawn through the gateway's process registry — the same path
    ``terminal(background=true)`` uses. Headless (windows_hide_flags =
    CREATE_NO_WINDOW only; the child inherits the gateway's hidden console,
    never a fresh allocation) and its output streams to the desktop app's
    built-in terminal pane as a read-only tab (agent.terminal.output, routed
    by session key). Returns (session, error_string_or_None)."""
    try:
        from terminal_backends.process_registry import process_registry
    except Exception as e:  # noqa: BLE001
        return None, f"process registry unavailable ({e})"
    bat = _bat_path()
    # bash runs this (registry wraps commands in a login shell); the quoted
    # path keeps backslashes intact and cmd.exe applies the bat's own
    # PATH/cwd setup unchanged — the bat stays the single source of truth.
    command = f'cmd.exe /c "{bat}"'
    # Ownership: the spawn hands the requesting session_key + task_id back so
    # the engine gets its terminal-pane tab + live log stream. (v1.12: the
    # task_box_hidden kwarg is gone — engine rows stay visible in the task
    # box; PR #168658 was re-scoped to the multi-GPU statusbar.)
    # v1.10: a recorded request session wins; otherwise fall back to the
    # ambient gateway session (the HERMES_SESSION_ID bridge — the same value the
    # registry attributes as parent_session_id). Sessionless triggers
    # (auxiliary/vision auto-detect requests, recovery outside request
    # context) used to spawn orphans: the desktop's per-session process.list
    # never surfaces a keyless process, so the terminal-pane tab + live log
    # stream silently did not exist.
    session_key=_state.get("last_session_key", "")
    if not session_key:
        try:
            from gateway.session_context import get_session_env
            session_key=get_session_env("HERMES_SESSION_ID", "")
        except Exception:  # noqa: BLE001 - older gateway without the bridge
            session_key=""
    spawn_kwargs = {
        "command": command,
        "cwd": str(Path(_CFG["basalt_dir"])),
        "use_pty": False,
        "persist_on_release": True,
        "session_key": session_key,
        "task_id": _state.get("last_task_id", ""),
    }
    try:
        session = process_registry.spawn_local(**spawn_kwargs)
        return session, None
    except Exception as e:  # noqa: BLE001
        return None, f"registry spawn failed ({e})"


def _spawn() -> bool:
    if _port_open():
        return True  # already up (adopted or mid-start)
    # our own spawn from moments ago is still coming up: never double-spawn
    alive, start_ref, _, _ = _handle_info()
    if alive and time.time() - start_ref < 20.0:
        return True
    if _basalt_pids():
        with _lock:
            _state["last_error"] = ("basalt.exe is already running but the port is not "
                                    "open yet (starting or loading); not spawning a second")
        return False
    need = int(_CFG["min_free_vram_mib"])
    if need > 0:
        free = _vram_free_mib()
        if free is not None and free < need:
            with _lock:
                _state["last_error"] = (
                    f"GPU {_CFG['gpu_index']} has {free} MiB free; Basalt needs >= {need} MiB "
                    f"(it requires the whole card). Free the GPU first — the llama.cpp stack "
                    f"must not be resident — then retry.")
            return False
    bat = _bat_path()
    if not bat.exists():
        with _lock:
            _state["last_error"] = f"start script not found: {bat}"
        return False
    now = time.time()
    if _CFG.get("desktop_tab", True):
        session, err = _registry_spawn()
        if session is not None:
            # The composer's background-task row and the terminal tab title both
            # render the first line of session.command — make it say what this
            # actually is (display-only; recovery re-validates PIDs, never
            # re-runs the command).
            try:
                session.command = (f"Basalt engine ({_CFG.get('model_name', 'basalt')}) — "
                                   "auto-managed by basalt-endpoint plugin")
            except Exception:  # noqa: BLE001
                pass
            _bind_and_watch(getattr(getattr(session, "process", None), "pid", 0))
            threading.Thread(target=_output_probe_worker, args=(session,),
                             daemon=True, name="basalt-output-probe").start()
            _ensure_app_monitor()
            _log_line(f"registry spawn: session={getattr(session, 'id', '?')} "
                      f"pid={getattr(session, 'pid', '?')}")
            with _lock:
                _state["reg_session"] = session
                _state["proc"] = None
                _state["logf"] = None
                _state["last_spawn"] = now
                _state["last_error"] = None
            return True
        with _lock:
            _state["last_error"] = f"{err}; fell back to the hidden-Popen path"
    # Fallback path: hidden Popen via the bat. CREATE_NO_WINDOW ONLY — the
    # child inherits the gateway's hidden console. DETACHED_PROCESS would
    # force a fresh console allocation, which Windows hands to Windows
    # Terminal WITH A WINDOW (the stray-terminal bug, fixed in v1.1).
    # stdout -> log file, so this path also survives a gateway restart.
    log = _home() / "logs" / "basalt-endpoint.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    flags = 0x08000000 if os.name == "nt" else 0
    try:
        logf = open(log, "ab", buffering=0)
        logf.write(
            f"\n=== [{time.strftime('%Y-%m-%d %H:%M:%S')}] spawned by basalt-endpoint plugin"
            f" via {bat} (fallback path)\n".encode())
        proc = subprocess.Popen(
            ["cmd.exe", "/c", str(bat)],
            stdout=logf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            creationflags=flags, close_fds=True,
            cwd=str(Path(_CFG["basalt_dir"])),
        )
        with _lock:
            _state["proc"] = proc
            _state["proc_start"] = now
            _state["logf"] = logf
            _state["reg_session"] = None
            _state["last_spawn"] = now
            _state["last_error"] = None
        # the fallback chain dies with the gateway too (same kill job)
        _bind_and_watch(proc.pid)
        _ensure_app_monitor()
        _log_line(f"fallback spawn: pid={proc.pid}")
        return True
    except Exception as e:  # noqa: BLE001
        with _lock:
            _state["last_error"] = f"spawn failed: {e}"
        return False


def _handle_info():
    """(alive, start_time, died_fast, handle_key) for whichever spawn path ran
    last. died_fast: the handle died within FAST_FAIL_SECONDS of starting (a
    crash loop worth backing off on). Registry sessions report exact exit
    timings; the Popen path approximates with detection time."""
    with _lock:
        proc, proc_start = _state["proc"], _state["proc_start"]
        reg = _state.get("reg_session")
    if proc is not None:
        if proc.poll() is None:
            return True, proc_start, False, ("popen", proc_start)
        return (False, proc_start,
                (time.time() - proc_start) < FAST_FAIL_SECONDS,
                ("popen", proc_start))
    if reg is not None:
        p = getattr(reg, "process", None)
        exited = bool(getattr(reg, "exited", False))
        alive = (not exited) and (p is None or p.poll() is None)
        started = float(getattr(reg, "started_at", 0.0) or 0.0)
        if alive:
            return True, started, False, ("reg", getattr(reg, "id", ""))
        died_at = float(getattr(reg, "exited_at", 0.0) or 0.0)
        fast = bool(died_at) and (died_at - started) < FAST_FAIL_SECONDS
        return False, started, fast, ("reg", getattr(reg, "id", ""))
    return False, 0.0, False, None


def _stop_server() -> None:
    with _lock:
        proc, logf = _state["proc"], _state["logf"]
        _state["proc"] = None
        _state["logf"] = None
        _state["reg_session"] = None
        _state["up_since"] = None
    if proc is not None and proc.poll() is None:
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
    if logf is not None:
        try:
            logf.close()
        except Exception:  # noqa: BLE001
            pass
    # Kills the real engine tree; the registry's bash/cmd wrappers then exit on
    # their own (their child died), the registry marks the session exited and
    # closes the app terminal tab via its on_close sink.
    _taskkill_basalt_tree()


def _idle_timeout_seconds() -> float:
    return float(_CFG["idle_timeout_minutes"]) * 60.0


def _respawn_backoff() -> float:
    with _lock:
        fails = _state["fast_fails"]
    return CRASH_BACKOFF_SECONDS if fails else MIN_RESPAWN_SECONDS


def _watchdog() -> None:
    while True:
        time.sleep(WATCHDOG_INTERVAL)
        try:
            with _lock:
                if _state["stop_requested"]:
                    return
                proc, last_spawn = _state["proc"], _state["last_spawn"]
                pinned, last_act = _state["pinned"], _state["last_activity"]
                port_up = _port_open()
                idle_timeout = _idle_timeout_seconds()

            if port_up:
                with _lock:
                    if _state["up_since"] is None:
                        _state["up_since"] = time.time()
                        up_since = _state["up_since"]
                    else:
                        up_since = _state["up_since"]
                    # stably up: any previous fast-fail concern is moot
                    _state["fast_fails"] = 0
                    owned = (_state["proc"] is not None
                             or _state.get("reg_session") is not None)
                # Idle reclamation only fires in the process that OWNS (or
                # pinned) the engine. A second plugin instance — e.g. a
                # companion dashboard process, which never sees request
                # activity (chats route through the gateway) — would
                # otherwise kill the live engine on its own blind up_since
                # clock (caught 2026-12-13: it taskkilled a 3-second-old
                # spawn). Side effect: a manually started (adopted) engine
                # is no longer auto-stopped by a non-owning watchdog — use
                # /basalt stop.
                if not pinned and owned:
                    ref = max(last_act or 0.0, up_since or 0.0)
                    if ref and (time.time() - ref) > idle_timeout:
                        _stop_server()
                continue

            # port down
            alive, start_ref, died_fast, handle_key = _handle_info()
            if alive:
                if time.time() - start_ref < PORT_GRACE_SECONDS:
                    continue  # still starting (bash -> cmd -> bat chain, or loading)
                # wedged past grace without the port: kill what we spawned
                try:
                    if proc is not None:
                        proc.kill()
                except Exception:  # noqa: BLE001
                    pass
                _taskkill_basalt_tree()
                with _lock:
                    _state["proc"] = None
                    _state["logf"] = None
                    _state["reg_session"] = None
                continue
            elif _basalt_pids():
                continue  # a manual/adopted basalt is starting; leave it alone

            # dead or never spawned: recover crash-fast, count the fail once
            with _lock:
                if (handle_key is not None
                        and _state.get("fast_fails_counted_for") != handle_key):
                    _state["fast_fails_counted_for"] = handle_key
                    if died_fast:
                        _state["fast_fails"] = _state.get("fast_fails", 0) + 1
                    else:
                        _state["fast_fails"] = 0  # a healthy run clears the concern

            active = pinned or (last_act and time.time() - last_act < idle_timeout)
            if active and time.time() - last_spawn >= _respawn_backoff():
                _spawn()
        except Exception:  # noqa: BLE001
            continue


def _ensure_watchdog() -> None:
    global _thread
    with _lock:
        if _thread is not None and _thread.is_alive():
            return
        t = threading.Thread(target=_watchdog, name="basalt-endpoint-watchdog", daemon=True)
        t.start()
        _thread = t


def _matches_request(model: str, base_url: str) -> bool:
    """Does an incoming request target OUR endpoint? Matches the configured
    model alias (case-insensitive substring) or the configured port."""
    name = str(_CFG["model_name"]).lower()
    if name and name in (model or "").lower():
        return True
    return f":{_CFG['port']}" in (base_url or "")


def _on_api_request(**kwargs):
    """pre_api_request / pre_auxiliary_call: lazily start the engine for
    requests targeting it."""
    try:
        model = str(kwargs.get("model") or "")
        base_url = str(kwargs.get("base_url") or "")
        session_id = str(kwargs.get("session_id") or "")
        task_id = str(kwargs.get("task_id") or "")
    except Exception:  # noqa: BLE001
        return
    if not _matches_request(model, base_url):
        return
    with _lock:
        _state["last_activity"] = time.time()
        was_stopped = _state["stop_requested"]
        if session_id:
            # the registry streams our spawn's output to this session's
            # terminal pane in the desktop app
            _state["last_session_key"] = session_id
        if task_id:
            # ownership metadata for the spawned registry session
            _state["last_task_id"] = task_id
        if was_stopped:
            # a fresh request IS the intent to run: re-arm past /basalt stop
            _state["stop_requested"] = False
    if was_stopped:
        _ensure_watchdog()  # stop killed the watchdog thread; re-arm it
    if _ready():
        return
    _spawn()
    deadline = time.time() + HOOK_WAIT_SECONDS
    while time.time() < deadline:
        if _ready():
            return
        time.sleep(0.5)


def _config_vision():
    """The vision modes basalt_config.json asks for (read-only — the config
    file belongs to basalt and the user). None when it cannot be read, so the
    drift check in _vision_state stays silent instead of guessing."""
    try:
        text = (Path(_CFG["basalt_dir"]) / "basalt_config.json").read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001
        return None
    return re.findall(r'"vision"\s*:\s*"([^"]*)"', text)


def _vision_state(h: dict) -> str:
    """Live vision text (+ trailing space) for /basalt status, with a drift
    warning when basalt_config.json and the running engine disagree. basalt's
    /health carries the only ground truth (images: true/false), and the config
    only applies at engine start — a mismatch means "restart to apply"."""
    live = h.get("images")
    if live is None:
        return ""
    vis = "vision: on. " if live else "vision: off. "
    modes = _config_vision()
    if modes is None:
        return vis
    on = [m for m in modes if str(m).strip().lower() != "off"]
    if bool(live) != bool(on):
        if on:
            return (vis + f'warning: basalt_config.json asks for vision "{on[0]}" '
                    "but the running engine reports images off — vision applies at "
                    "engine start; restart it to pick the config up. ")
        return (vis + "warning: the running engine reports images on but "
                "basalt_config.json does not ask for vision — it was likely "
                "started with a --vision override. ")
    return vis


def _status() -> str:
    with _lock:
        proc = _state["proc"]
        reg = _state.get("reg_session")
        up_since = _state["up_since"]
        last_activity = _state["last_activity"]
        last_error = _state["last_error"]
        stopped = _state["stop_requested"]
        pinned = _state["pinned"]
    host, port = _probe_host(), _CFG["port"]
    idle_min = _CFG["idle_timeout_minutes"]
    free = _vram_free_mib()
    vram_txt = f"GPU{_CFG['gpu_index']} free {free} MiB." if free is not None else ""
    up = _port_open()
    if up:
        h = _health() or {}
        if h.get("loaded") is not True:
            return (f"basalt ({_CFG['model_name']}) starting on {host}:{port} — "
                    f"engine still loading{_loading_progress()}. {vram_txt}")
        if proc is not None and proc.poll() is None:
            owner = f"pid {proc.pid} (hidden Popen; log: logs/basalt-endpoint.log)"
        elif reg is not None and not getattr(reg, "exited", False):
            owner = f"app terminal tab (registry {getattr(reg, 'id', '?')})"
        else:
            owner = "adopted (external)"
        if up_since:
            age = int(time.time() - up_since)
            age_s = f"{age // 3600}h{(age % 3600) // 60:02d}m{age % 60:02d}s"
        else:
            age_s = "recently up"
        if pinned:
            mode = "PINNED (no auto-stop; /basalt stop to release)"
        elif last_activity:
            remain = max(0, int(idle_min * 60 - (time.time() - last_activity)))
            mode = (f"auto-stops in ~{remain // 60}m from last use" if remain >= 60
                    else f"auto-stops in ~{remain}s from last use")
        else:
            mode = f"auto-stops after ~{idle_min} min from first request"
        vis_txt = _vision_state(h)
        return (f"basalt ({_CFG['model_name']}) UP on {host}:{port} — {owner}, "
                f"serving {age_s}. {mode}. {vis_txt}{vram_txt}")
    if stopped:
        extra = f" last error: {last_error}" if last_error else ""
        return f"basalt STOPPED (auto-start off){extra}. /basalt start to bring it back."
    hint = f" last error: {last_error}" if last_error else ""
    path_note = ("its log streams to the app terminal pane"
                 if _CFG.get("desktop_tab", True)
                 else "its log goes to logs/basalt-endpoint.log")
    return (f"basalt ({_CFG['model_name']}) not running (lazy start) — it starts "
            f"automatically on your next message to '{_CFG['model_name']}' "
            f"(cold load takes a few minutes; the first message may need a retry; "
            f"{path_note}). {vram_txt}{hint}")


def _cmd_basalt(raw_args: str):
    args = (raw_args or "").strip().lower()
    host, port = _probe_host(), _CFG["port"]
    if args.startswith("stop"):
        _stop_server()
        with _lock:
            # suppress the watchdog until the next request re-arms it
            _state["stop_requested"] = True
            _state["pinned"] = False
            _state["fast_fails"] = 0
        return (f"basalt stopped, VRAM released. The next message to "
                f"'{_CFG['model_name']}' starts it again (headless). "
                f"/basalt start to bring it up now and pin it.")
    if args.startswith("start"):
        with _lock:
            _state["stop_requested"] = False
            _state["pinned"] = True
            _state["last_activity"] = time.time()
            _state["last_spawn"] = 0.0
            _state["fast_fails"] = 0
        _ensure_watchdog()
        if not _port_open():
            _spawn()
        return (f"basalt starting on {host}:{port} (hidden, cold load takes a few "
                f"minutes) and PINNED — it will not auto-stop. Check with /basalt.")
    if args:
        return "Usage: /basalt | /basalt start (pin) | /basalt stop"
    return _status()


def register(ctx):
    """Gateway-startup entry point (lazy: spawns nothing here)."""
    global _CFG
    # Retire a stale watchdog thread left over from a previous module instance
    # (hot reload re-runs register() in the same process; the old daemon
    # thread's loop exits when it sees stop_requested=True).
    try:
        with _lock:
            _state["stop_requested"] = True
        old = _thread
        if old is not None and old.is_alive():
            old.join(timeout=WATCHDOG_INTERVAL + 5)
    except Exception:  # noqa: BLE001
        pass
    with _lock:
        _state["stop_requested"] = False
    _CFG = _load_config(ctx)
    try:
        ctx.register_command(
            "basalt", _cmd_basalt,
            description=("Basalt engine status/control (lazy start on first "
                         "request, idle auto-stop, VRAM guard; settings editable "
                         "in plugin config)"),
            args_hint="start|stop",
        )
        ctx.register_hook("pre_api_request", _on_api_request)
        ctx.register_hook("pre_auxiliary_call", _on_api_request)
    except Exception:  # noqa: BLE001
        pass
    _ensure_watchdog()
    if hasattr(ctx, "logger"):
        ctx.logger.info(
            "basalt-endpoint: lazy watchdog armed for '%s' on %s:%s (bat=%s, "
            "idle=%sm, min_free_vram=%sMiB on GPU%s, desktop_tab=%s)",
            _CFG["model_name"], _probe_host(), _CFG["port"], _bat_path(),
            _CFG["idle_timeout_minutes"], _CFG["min_free_vram_mib"], _CFG["gpu_index"],
            _CFG.get("desktop_tab", True),
        )
