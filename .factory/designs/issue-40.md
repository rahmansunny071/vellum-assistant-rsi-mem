# Issue #40: memory worker and daemon log after a workspace import

## Problem

A workspace import (`.vbundle` commit, URL or staged-path stream, or snapshot restore) moves the live
workspace's entries aside and puts the bundle's in their place. The daemon resets its own SQLite
connection, but:

- The memory worker is a separate process. Its PID file lives in the workspace root, so it moves aside
  with everything else. Until its PID-file guard notices (up to 15 s) it keeps the moved databases
  open; then it evicts itself. The memory worker has no liveness supervisor, so nothing starts a new
  one, and jobs queued after the import never run.
- The daemon's pino file destination keeps the moved log file's descriptor.

## Fix

`runtime/migrations/import-workers.ts` exports `withWorkersPausedForImport(run)`, used by all four
import entry points (`migration-routes.ts` x3, `backup-routes.ts` x1):

1. Before the import: `stopMemoryWorkerProcessAndWait()` (SIGTERM, wait up to
   `ORPHAN_STOP_TIMEOUT_MS`, SIGKILL if it still reads as the worker, release the PID file).
2. Run the import.
3. Afterwards, success or failure: `reopenLogFile()` rebuilds the root logger at the live path, and
   the memory worker is spawned again if it was running before. A worker that was not running stays
   stopped, so an operator's `assistant memory worker stop` is kept.

`stopWorkerProcessAndWait` in `util/worker-process.ts` shares its SIGTERM, wait and SIGKILL sequence
with the orphan reclaim path (`terminateWorkerPid`).

## Not covered

The schedule worker has a liveness supervisor, so it already comes back after its PID-file guard
evicts it; it is left as is. The monitoring and routes workers are not changed either.

## Tests

- `runtime/migrations/__tests__/import-workers.test.ts`: order (stop, import, reopen log, start),
  no restart when the worker was not running, restart on a failed import, and a guard that every
  import call in the two route files sits inside the wrapper.
- `util/__tests__/worker-process-stop-and-wait.test.ts`: a real child process is stopped, waited for
  and its PID file released.
- `__tests__/logger.test.ts`: after the log file is moved away, `reopenLogFile()` makes later lines
  land in a new file at the live path (fails without the reopen).
