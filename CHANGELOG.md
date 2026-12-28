# Changelog

## Unreleased

- Report expected state-directory filesystem, malformed marker and Unix-socket bind failures with actionable, path-free diagnostics.
- Detect early self-test daemon exit and startup timeout without a traceback; preserve the refusal to overwrite existing socket paths.
- Add isolated startup regression tests and recovery guidance.

## v0.1.0 — 2026-12-21

Initial public release of the local Linux task and resource coordinator.

- Unix-domain socket CLI and SQLite-backed coordination daemon.
- Task and resource leases, baton epochs, checkpointing, team status, audit and local exports.
- Lease-boundary and unavailable-service regression coverage; isolated CLI self-test.
- Non-root installer, MIT license and documented trusted-account security model.
- Automated CI configuration, reproducible demo and contribution guidance.

The coordinator is advisory and local-only. It is not a secure multi-tenant service or a remote execution system.
