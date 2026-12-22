---
name: gammadrilon-zapret-compat
description: Diagnose and maintain Gammadrilon integration with Flowseal zapret, including strategy parsing, service management, and updates across zapret 1.x and 2.0.
---

# Gammadrilon and zapret compatibility

Use this for the integration in this repository. Read the current implementation in `gd_zapret.py`, `gd_zapret_ui.py`, `gd_zapret_update.py`, and `gd_gpu_service.py`, and relevant `tests/test_zapret*.py` before changing behavior. Inspect the selected Flowseal package rather than assuming its format has stayed unchanged.

## Compatibility points

- Flowseal 1.x uses `winws.exe`; Flowseal 2.0 uses `winws2.exe`. Detect the engine used by the selected strategy, the running process, and the archive being installed. An ambiguous mixed folder should not silently select the wrong engine.
- The 2.0 `general*.bat` strategies use caret continuations that can include empty lines and variables such as `%BIN%`, `%LISTS%`, `%LUA%`, GameFilter and YouTube WS settings. Resolve supported variables according to the package's own `service.bat` and current `.enabled` files; report unknown syntax safely rather than launching a truncated command.
- A 2.0 service needs `--chdir` for its Lua files. Compare a constructed service command against the actual Windows service `ImagePath` with Windows command-line parsing and normalized paths; do this read-only. Distinguish the UI's selected strategy from the strategy of the active service.
- The service PID from `sc queryex` can be labeled `PID` or `ID_процесса`. Use that PID to associate the service with its process instead of taking the first matching process. Check service and process ownership before replacing files or stopping anything.
- Flowseal 2.0 can store `LOCAL_VERSION` in `service.bat`. Update validation must handle either engine, preserve user lists and `.enabled` settings, reject unsafe archives, and restore the old files and service configuration if the replacement cannot start.

## Verification

Use temporary copies, isolated app-data paths, and mocked process or service operations for changes. When an active bypass is in use, prefer read-only inspection; do not interrupt it just to run tests. Compare parser output with the local package's batch variables and, where available, the currently installed service command. Run the relevant zapret tests for both generations and report separately whether a live service restart, update, and network behavior were actually tested.
