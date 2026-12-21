# zp9-coord

[![CI](https://github.com/PacharawutP/zp9-coord/actions/workflows/ci.yml/badge.svg)](https://github.com/PacharawutP/zp9-coord/actions/workflows/ci.yml) [![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**A local task and resource coordinator for human and agent teams on Linux.**

Two coding sessions can accidentally claim the same work or act on an old handoff. zp9-coord gives them a shared place to claim a task, record a checkpoint, and hand off coordination. It keeps state in SQLite and communicates through a Unix-domain socket. No model API, hosted service, database server, or pip dependencies are required.

This is the first open-source version (v0.1.0) of zp9-coord. It is not an MCP server, a remote execution service, or a substitute for operating-system and repository permissions.

## See it in action

![A real isolated CLI demo: accepted claim, competing claim rejected, baton handoff and stale epoch rejected](docs/demo.png)

[Watch the demo video](docs/demo.mp4) · [Quick start](docs/QUICKSTART.md) · [Contributing](CONTRIBUTING.md) · [Roadmap](docs/ROADMAP.md)

Run the same synthetic example with `python3 -I -B examples/demo.py` from a source checkout. It does not touch existing state.

## Install

Requirements: Linux with Unix sockets and SO_PEERCRED, and Python 3.8+ with its standard-library sqlite3 module. Run as an ordinary user. Use a fresh installation directory; the installer will not overwrite an existing installation. No service files or system packages are installed.

```sh
prefix="$HOME/.local/opt/zp9-coord"
python3 install.py --prefix "$prefix"
python3 "$prefix/zp9-coord" self-test
```

## Try it locally

In terminal 1, start the coordinator in the foreground. Use a short, fresh path controlled by your user and keep it private.

```sh
state_dir=$(mktemp -d)
printf 'State directory: %s\n' "$state_dir"
python3 "$HOME/.local/opt/zp9-coord/zp9_coord_daemon.py" --state-dir "$state_dir"
```

In terminal 2, paste that state directory instead of the placeholder:

```sh
prefix="$HOME/.local/opt/zp9-coord"
state_dir='/paste/the/state/directory'
coord() { python3 "$prefix/zp9-coord" --socket "$state_dir/coord.sock" "$@"; }
coord status
coord lock-acquire --key task:demo --type task --project demo --actor worker-a --lease 60 --purpose "Review the demo task"
coord lock-release --key task:demo --actor worker-a
```

Stop the foreground daemon with Ctrl+C. Keep the state directory if you want to inspect or reuse the local records. An unclean shutdown can leave a socket path behind; the next start refuses to replace it. Use a new private state directory for another demo rather than deleting files blindly. Do not use this candidate with a production database.

## What is in scope

- Time-limited claims for tasks or named resources, checked by the coordinator.
- A coordination baton with an epoch for detecting stale updates.
- Task status, checkpoints, review workflow, and local audit snapshots.
- A dependency-free CLI for scripts and assistants. Run `python3 "$prefix/zp9-coord" --help` for commands.

All callers admitted under the same OS account share authority. Actor labels are not authentication; QA separation is a workflow check, not protection from a hostile process running as the same user. A lock is advisory outside this service. See [SECURITY.md](SECURITY.md).

## Lease behavior and connection errors

A lease is expired at its expiry timestamp, not after the next claim. Task updates and checkpoints need a live baton. After expiry, the previous holder cannot renew by heartbeat; use `baton-take` to start a new epoch. A resource or task lock that has expired must be explicitly acquired again, not renewed by heartbeat. A normal release refuses an expired lock; explicit forced cleanup is reserved for trusted callers. An epoch-scoped claim requires a live matching baton; an unscoped claim retains its own independent lease. These rules enforce coordination semantics among trusted callers, not OS authorization.

If the local socket is unavailable, the CLI returns a structured error with a nonzero exit code and does not fall back to opening SQLite. After a connection failure during an update, inspect current state before retrying: the service might have accepted the operation before delivery of the response failed.

Run `python3 -I -B test_regressions.py` from the source checkout to check lease boundaries and CLI socket handling. The installed-copy self-test above covers the normal local workflow.

## Community

Report reproducible bugs or suggest features via [Issues](https://github.com/PacharawutP/zp9-coord/issues). Contributions are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md), [CHANGELOG.md](CHANGELOG.md) and the [roadmap](docs/ROADMAP.md).

## Licensing

Licensed under the [MIT License](LICENSE).
