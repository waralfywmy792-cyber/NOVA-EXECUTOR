# NOVA Crypto (Rust core)

Pure-Rust, dependency-free core for the Encryption system: SHA-256
fingerprints and constant-time fingerprint comparison, matching the
Python envelope fingerprints.

Build and test where a Rust toolchain exists:

```sh
cargo test
cargo run -- fingerprint "training-lab-demo-text"
```

Status in the current build environment: **not built here** — this
environment has no `cargo`/`rustc`, so the crate is written with unit
tests but unverified by compilation in this environment. The Python
core (`nova_api/services/crypto.py`, AES-256-GCM via the installed
`cryptography` library) is the tested, running implementation and
does not depend on this crate.
