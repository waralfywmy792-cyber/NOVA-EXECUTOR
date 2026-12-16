# VAX frontend helper (TypeScript)

`vax.ts` mirrors the Python VAX routing table so the web UI can
preview which specialised systems a command will hit before anything
runs. Execution stays on the server, behind authentication and human
approval for high-risk steps.

Test (Node >= 22, training-lab commands only):

```bash
node systems/vax-ts/vax.test.mjs
```
