import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { afterAll, describe, expect, test } from "bun:test";

import { isProcessAlive } from "../process-liveness.js";
import { stopWorkerProcessAndWait } from "../worker-process.js";

const root = mkdtempSync(join(tmpdir(), "worker-stop-wait-"));
const scriptDir = join(root, "fake", "kind");
mkdirSync(scriptDir, { recursive: true });
const script = join(scriptDir, "worker.ts");
writeFileSync(script, "setInterval(() => {}, 1_000);\n");
const entry = pathToFileURL(script);

afterAll(() => {
  rmSync(root, { recursive: true, force: true });
});

describe("stopWorkerProcessAndWait", () => {
  test("stops a running worker, waits for it to exit and releases its PID file", async () => {
    const pidPath = join(root, "running.pid");
    const child = Bun.spawn({
      cmd: [process.execPath, script],
      stdout: "ignore",
      stderr: "ignore",
    });
    writeFileSync(pidPath, String(child.pid));
    // Wait until the child's command line is readable as this worker.
    await Bun.sleep(200);

    const { before, stopped } = await stopWorkerProcessAndWait(pidPath, entry);

    expect(before).toEqual({ status: "running", pid: child.pid });
    expect(stopped).toBe(true);
    expect(isProcessAlive(child.pid)).toBe(false);
    expect(existsSync(pidPath)).toBe(false);
  });

  test("reports not_running when there is no PID file", async () => {
    const { before, stopped } = await stopWorkerProcessAndWait(
      join(root, "missing.pid"),
      entry,
    );

    expect(before.status).toBe("not_running");
    expect(stopped).toBe(true);
  });
});
