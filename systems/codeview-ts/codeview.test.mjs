// Node test for the Code View path guard, mirroring the TS rules.
// Run: node systems/codeview-ts/codeview.test.mjs
import assert from "node:assert";

const ALLOWED_DIRS = ["nova_api", "web", "docs", "database", "systems", "tests"];
const ROOT_FILES = ["README.md", "pyproject.toml", "Dockerfile",
  "Dockerfile.worker", "Procfile"];
const DENIED = ["secret", "credential", "password", "private_key",
  "id_rsa", "token"];

function check(raw) {
  const path = (raw || "").trim();
  if (!path || path.includes("\\")) return false;
  if (path.startsWith("/") || path.split("/").includes("..")) return false;
  const name = path.split("/").pop().toLowerCase();
  if (name.startsWith(".env") || name.endsWith(".db")
      || DENIED.some((w) => name.includes(w))) return false;
  const parts = path.split("/");
  if (parts.length === 1) return ROOT_FILES.includes(parts[0]);
  return ALLOWED_DIRS.includes(parts[0]);
}

assert.equal(check("nova_api/services/codeview.py"), true);
assert.equal(check("README.md"), true);
assert.equal(check("../etc/passwd"), false);
assert.equal(check("/etc/passwd"), false);
assert.equal(check(".env"), false);
assert.equal(check("nova_api/secret_keys.py"), false);
assert.equal(check("nova.db"), false);
console.log("codeview path guard: all checks passed");
