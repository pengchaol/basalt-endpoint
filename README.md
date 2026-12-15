# basalt-endpoint

Hermes gateway plugin that lazily starts the **Basalt** inference engine the
first time a chat request targets its model — pick the model in the picker and
chat; the engine starts headless in the background. No more running
`start-basalt.bat` by hand.

## What it does

- **Lazy start** on the first request matching the configured model alias or
  port (`pre_api_request` + `pre_auxiliary_call` hooks).
- Spawns through the gateway's process registry → fully headless (no stray
  console window), and the server log streams into the desktop app's built-in
  terminal pane as a clearly named read-only tab.
- **`/basalt start|stop|status`** chat commands. `stop` re-arms: the next
  message to the model cold-starts the engine again.
- **VRAM guard**: refuses to spawn while another stack holds too little free
  VRAM on the target GPU (`min_free_vram_mib`, `gpu_index`).
- **Idle auto-stop** (`idle_timeout_minutes`) frees the GPU; crash recovery
  with backoff; adopts an engine already running on the port.
- **Dies with the gateway** (Windows `KILL_ON_JOB_CLOSE` job bound at spawn)
  and — optionally, default on — stops ~20 s after the desktop app exits
  (`kill_on_app_quit`; the gateway itself outlives an app quit, so the app
  process is watched directly, armed only when it was running at spawn).
- **v1.7**: the engine attaches to the requesting chat session (terminal tab +
  live log) via `session_key`/`task_id` on the registry spawn. (v1.12 removed
  the `task_box_hidden` flag that accompanied it — engine rows stay visible
  in the task box.)
- **v1.8**: stray-window-proof helpers — every subprocess call passes
  `CREATE_NO_WINDOW` explicitly, so the watchdog stays window-free even
  inside a console-less host process — and idle auto-stop restricted to the
  process that owns (or pinned) the engine, so a second plugin instance can
  never kill a live engine on a blind idle clock.
- **v1.9**: `/basalt` status reports the engine's live vision state and warns
  when `basalt_config.json` and the running engine disagree — vision applies
  at engine start, so a mismatch means "restart to apply". The config file
  stays the single source of truth (read-only to the plugin).
- **v1.10–v1.12**: the lazy spawn attributes the engine to the requesting
  conversation even when the triggering request carries no session (ambient
  session fallback — the engine's terminal tab always routes correctly);
  `task_box_hidden` dropped in v1.12, so engine rows stay visible in the
  task box.

## Requirements

- Windows host with the Hermes gateway (process registry access).
- A Basalt installation providing `start-basalt.bat` (PATH / vcredist / CUDA
  setup) and `basalt_config.json` (port must match the plugin's `port`
  setting).
- `nvidia-smi` on PATH (VRAM guard).

## Install

Copy this directory to the Hermes plugins dir —
`%LOCALAPPDATA%\hermes\plugins\basalt-endpoint\` on Windows — and restart the
gateway. Settings live under `plugins.entries.basalt-endpoint.settings`; see
`plugin.yaml`'s config schema (`model_name`, `port`, `basalt_dir`, `bat`,
`idle_timeout_minutes`, `min_free_vram_mib`, `gpu_index`, `desktop_tab`,
`kill_on_app_quit`).

## Note

Defaults are portable: `basalt_dir` falls back to `~/basalt` when unset —
point it at your Basalt installation (the directory with `start-basalt.bat`
and `basalt_config.json`), and set `gpu_index` / `min_free_vram_mib` for
your card.

## Changelog

See the module docstring in `basalt_endpoint.py` (v1.0 → v1.12).
