/**
 * Keep out-of-process workers and the daemon log on the live workspace across
 * a workspace import.
 *
 * An import (`.vbundle` commit or snapshot restore) moves the live workspace's
 * entries aside and puts the bundle's in their place. The daemon resets its
 * own SQLite connection, but the memory worker is a separate process: left
 * running, it keeps the moved databases open until its PID-file guard evicts
 * it, and nothing respawns it, so jobs queued after the import never run. The
 * daemon's log file descriptor likewise follows the moved file.
 *
 * {@link withWorkersPausedForImport} stops the memory worker before the swap
 * (waiting for it to exit), runs the import, then reopens the log file and
 * starts the worker again on the restored workspace. A worker that was not
 * running before the import stays stopped, so an operator's stop is kept.
 */

import {
  spawnMemoryWorkerProcess,
  stopMemoryWorkerProcessAndWait,
} from "../../plugins/defaults/memory/worker-control.js";
import { getLogger, reopenLogFile } from "../../util/logger.js";

const log = getLogger("import-workers");

export interface ImportWorkerControl {
  stopMemoryWorker: typeof stopMemoryWorkerProcessAndWait;
  startMemoryWorker: () => Promise<unknown>;
  reopenLog: () => void;
}

const defaultControl: ImportWorkerControl = {
  stopMemoryWorker: stopMemoryWorkerProcessAndWait,
  startMemoryWorker: () =>
    spawnMemoryWorkerProcess({ terminateOnTimeout: false }),
  reopenLog: reopenLogFile,
};

export async function withWorkersPausedForImport<T>(
  run: () => Promise<T> | T,
  control: ImportWorkerControl = defaultControl,
): Promise<T> {
  let restartMemoryWorker = false;
  try {
    const { before, stopped } = await control.stopMemoryWorker();
    restartMemoryWorker = before.status === "running";
    if (!stopped) {
      log.warn(
        { pid: before.pid },
        "Memory worker did not exit before the import; it may keep the pre-import databases open",
      );
    }
  } catch (err) {
    log.warn({ err }, "Failed to stop the memory worker before the import");
  }

  try {
    return await run();
  } finally {
    try {
      control.reopenLog();
    } catch (err) {
      log.warn({ err }, "Failed to reopen the log file after the import");
    }
    if (restartMemoryWorker) {
      try {
        await control.startMemoryWorker();
      } catch (err) {
        log.warn(
          { err },
          "Failed to restart the memory worker after the import",
        );
      }
    }
  }
}
