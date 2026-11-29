import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, test } from "bun:test";

import type { WorkerProcessStatus } from "../../../util/worker-process.js";
import {
  type ImportWorkerControl,
  withWorkersPausedForImport,
} from "../import-workers.js";

function fakeControl(
  before: WorkerProcessStatus,
  calls: string[],
  opts: { stopThrows?: boolean } = {},
): ImportWorkerControl {
  return {
    stopMemoryWorker: async () => {
      calls.push("stop");
      if (opts.stopThrows) {
        throw new Error("EPERM");
      }
      return { before, stopped: true };
    },
    startMemoryWorker: async () => {
      calls.push("start");
    },
    reopenLog: () => {
      calls.push("reopen-log");
    },
  };
}

describe("withWorkersPausedForImport", () => {
  test("stops a running memory worker before the import and starts it again after", async () => {
    const calls: string[] = [];
    const result = await withWorkersPausedForImport(
      () => {
        calls.push("import");
        return "ok";
      },
      fakeControl({ status: "running", pid: 4242 }, calls),
    );

    expect(result).toBe("ok");
    expect(calls).toEqual(["stop", "import", "reopen-log", "start"]);
  });

  test("leaves a worker that was not running stopped", async () => {
    const calls: string[] = [];
    await withWorkersPausedForImport(
      async () => {
        calls.push("import");
      },
      fakeControl({ status: "not_running" }, calls),
    );

    expect(calls).toEqual(["stop", "import", "reopen-log"]);
  });

  test("restarts the worker and reopens the log when the import fails", async () => {
    const calls: string[] = [];
    await expect(
      withWorkersPausedForImport(
        async () => {
          calls.push("import");
          throw new Error("write_failed");
        },
        fakeControl({ status: "running", pid: 4242 }, calls),
      ),
    ).rejects.toThrow("write_failed");

    expect(calls).toEqual(["stop", "import", "reopen-log", "start"]);
  });

  test("still runs the import when stopping the worker throws", async () => {
    const calls: string[] = [];
    await withWorkersPausedForImport(
      async () => {
        calls.push("import");
      },
      fakeControl({ status: "running", pid: 4242 }, calls, {
        stopThrows: true,
      }),
    );

    expect(calls).toEqual(["stop", "import", "reopen-log"]);
  });
});

describe("import entry points pause the workers", () => {
  // Every workspace import or restore must go through the wrapper, or the
  // memory worker keeps the pre-import databases open and stops draining jobs.
  const routesDir = join(import.meta.dir, "..", "..", "routes");
  const files = ["migration-routes.ts", "backup-routes.ts"];
  const importCall =
    /\b(?:streamCommitImport|commitImport|restoreFromSnapshot)\(/;

  for (const file of files) {
    test(`${file}: each import call is inside withWorkersPausedForImport`, () => {
      const lines = readFileSync(join(routesDir, file), "utf-8").split("\n");
      const callLines = lines
        .map((line, i) => ({ line, i }))
        .filter(
          ({ line }) =>
            importCall.test(line) &&
            !line.trim().startsWith("//") &&
            !line.trim().startsWith("*"),
        );
      expect(callLines.length).toBeGreaterThan(0);
      for (const { i } of callLines) {
        const window = lines.slice(Math.max(0, i - 3), i + 1).join("\n");
        expect(window).toContain("withWorkersPausedForImport(");
      }
    });
  }
});
