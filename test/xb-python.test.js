// The product is the Python tool in tools/xb. project-ci runs `npm test`, so this
// runs its offline suite (synthetic data, no network, no model) as part of that check.
import { strictEqual } from "node:assert";
import { spawnSync } from "node:child_process";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

test("tools/xb Python suite passes", { timeout: 600000 }, () => {
  const cwd = fileURLToPath(new URL("../tools/xb/", import.meta.url));
  const run = spawnSync("python3", ["-m", "unittest"], {
    cwd,
    encoding: "utf8",
    env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1" },
  });
  strictEqual(run.status, 0, `python3 -m unittest failed:\n${(run.stderr || "").slice(-4000)}`);
});
