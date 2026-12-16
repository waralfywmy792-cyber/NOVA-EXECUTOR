# VORX frontend helper (TypeScript)

`vorx.ts` mirrors the Python VORX routing table so the web UI can
preview which specialised systems a command will hit before anything
runs. Execution stays on the server, behind authentication and human
approval for high-risk steps.

Test (Node >= 22, training-lab commands only):

```bash
node systems/vorx-ts/vorx.test.mjs
```
