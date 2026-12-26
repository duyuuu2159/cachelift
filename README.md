> **Development has moved.** [Open the maintained project](https://github.com/duyuuu2159/opensource-lab/tree/main/kits/cachelift). This repository preserves the original versions and history.

# CacheLift

[简体中文](README.zh-CN.md) · [English](README.md)

**Move developer caches off a crowded Windows drive—without guessing, deleting, or trusting an unchecked copy.**

CacheLift is a local-first Python CLI for discovering the cache roots reported by npm, pip, and uv, previewing a move to another fixed drive, copying and SHA-256-verifying the tree, then replacing the original path with a Windows directory junction. It writes a local transaction journal and keeps the original as a rollback backup until you explicitly finalize.

> Alpha, Windows-first, no external Python dependencies. Do not use on a valuable cache until you have read the safety notes and tested the workflow on disposable data.

Use `cachelift --lang zh-CN --help` for Simplified Chinese. Place the language option before the subcommand. For scripting, `scan`, `plan` and `status` retain their original JSON schema with `--json`.

## Quick start

Python 3.12+ is required. Install in an isolated environment:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install .
```

Read-only inventory (asks installed tools for their configured paths):

```powershell
.\.venv\Scripts\cachelift.exe scan --json
```

Preview a specific cache (the destination root must already exist on another fixed local drive):

```powershell
.\.venv\Scripts\cachelift.exe plan "$env:LOCALAPPDATA\npm-cache" --to D:\CacheLift
```

After closing package-manager installs/builds that could write to the cache, run the explicit transaction:

```powershell
.\.venv\Scripts\cachelift.exe move "$env:LOCALAPPDATA\npm-cache" --to D:\CacheLift --yes
$id = Read-Host 'Enter the transaction ID returned by move'
.\.venv\Scripts\cachelift.exe verify $id
```

`move` copies into a unique staging directory on the destination volume, checks every file's SHA-256 against the original snapshot, confirms the source metadata did not change during copy, renames the staged tree into place, retains the original directory on its original volume, and installs/verifies a junction at the original path.

When you have confirmed your package manager still works, permanently remove the retained original to reclaim its space:

```powershell
.\.venv\Scripts\cachelift.exe finalize $id --yes
```

This deletion is irreversible. Before finalizing, rollback can restore the original tree immediately while leaving the relocated copy untouched:

```powershell
.\.venv\Scripts\cachelift.exe rollback $id --yes
```

After finalization, rollback must copy the destination tree back and therefore needs sufficient free space on the source drive. CacheLift never automatically deletes the relocated copy.

## Commands

| Command | Effect |
| --- | --- |
| `scan` | Query npm, the current Python's pip, and uv for configured cache roots; read-only size inventory. |
| `plan SOURCE --to DESTINATION_ROOT` | Validate paths and estimate bytes/free space; no mutation. |
| `move SOURCE --to DESTINATION_ROOT --yes` | Explicitly copy, verify, retain backup, and create a junction. |
| `verify ID` | Check that the source junction points to the recorded real destination. |
| `status` | List local transaction journals. |
| `rollback ID --yes` | Restore the original backup; retain the relocated tree. |
| `finalize ID --yes` | Delete the retained original backup after verifying the live junction. |
| `recover ID` | Reconcile only unambiguous interrupted states; ambiguous state is left untouched. |

Pass `--state-dir PATH` to transaction commands for isolated/test transactions. Otherwise journals live under `%LOCALAPPDATA%\CacheLift\transactions`.

## Safety model

- `scan`, `plan`, `verify`, and `status` do not intentionally mutate cache contents. `scan` invokes installed manager CLI commands only to ask for their configured cache directory.
- `move` and `rollback` require `--yes`. `finalize` additionally deletes the original backup and requires its own `--yes`.
- Only absolute cache roots discovered from npm/pip/uv are surfaced by `scan`; no package-manager internals are guessed. `move` accepts an explicit path so users can review it first.
- `move` refuses UNC/network/removable paths, same-drive or overlapping paths, reparse points anywhere in the selected path, nested symlinks/junctions, non-regular entries, inadequate free space, and existing generated targets.
- The source tree is hashed before mutation. Each copied stream is compared to that snapshot, destination bytes are re-read and verified, and source metadata is checked again before the original path is renamed.
- The original is renamed—not deleted—on its own drive. The new target is committed by same-volume rename before a junction is made. A JSON journal is atomically replaced as the operation advances.
- CacheLift never kills processes. Close npm/pip/uv work that may be writing to the selected cache. A concurrent writer may still race the operation; observed changes cause it to abort before replacing the source.
- Do not use `finalize` until the package manager works through the junction and you have decided the original backup is no longer needed.

## Scope and limitations

- This alpha executes relocation only on Windows with a fixed local drive that supports directory junctions. It does not require the Windows symlink privilege.
- Discovery covers npm, the currently running Python interpreter's pip cache, and uv when installed. Other Python environments and custom caches can be passed explicitly to `plan`/`move`.
- Junctions affect path access, not package-manager configuration. The cache remains reachable at its original configured path.
- Journals are local recovery records, not a substitute for backups. Never relocate system directories or active databases with this tool.
- Cache contents are treated as data, never executed or uploaded. CacheLift has no telemetry or network client.

## Development

```powershell
.\.venv\Scripts\python -m unittest discover -s tests -v
.\.venv\Scripts\python -m cachelift --help
```

The test suite uses throwaway directories and never moves the user's real caches. Windows transaction tests automatically choose another writable fixed local drive; if none is available, only that integration class is skipped. Set `CACHELIFT_TEST_DEST_ROOT` to an existing dedicated directory on a different fixed drive when the volume root is not writable.

## Open source

MIT licensed. [简体中文](README.zh-CN.md) · [Contributing](CONTRIBUTING.md)
