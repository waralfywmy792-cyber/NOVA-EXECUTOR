// Run with: node systems/vorx-ts/vorx.test.mjs
// Node >= 22 strips TypeScript types natively, so this imports vorx.ts
// directly.  Training-lab commands only.
import assert from "node:assert";
import { previewRoute, statusLabelAr } from "./vorx.ts";

const composite = previewRoute("نقي النص وشفره وامسح بالرادار");
assert.deepStrictEqual(composite.systems, ["stealth", "crypto", "radar"]);
assert.deepStrictEqual(composite.steps, [
  "stealth.redact",
  "crypto.encrypt",
  "radar.scan",
]);
assert.strictEqual(composite.matched, true);

const none = previewRoute("احكيلي نكتة");
assert.strictEqual(none.matched, false);
assert.deepStrictEqual(none.steps, []);

const planned = previewRoute("ابدأ التجربة");
assert.strictEqual(planned.matched, false);

assert.strictEqual(statusLabelAr("awaiting_approval"), "مستني موافقتك");
console.log("vorx.ts: all checks passed", composite.summaryAr);
