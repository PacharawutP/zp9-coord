# Quick start

## Requirements

Linux, Python 3.8+ with sqlite3, an ordinary (non-root) user, and working Unix-domain sockets with SO_PEERCRED. Use your own trusted OS account: actor labels are not identities and the coordinator cannot lock files outside its service.

## Run a complete example

```sh
git clone https://github.com/PacharawutP/zp9-coord.git
cd zp9-coord
sha256sum -c SHA256SUMS.txt
python3 -I -B examples/demo.py
```

This starts a disposable daemon in a private temporary directory, makes real CLI calls, and cleans up the daemon and state afterward. It shows a successful task claim, a rejected competing claim, a baton handoff, a rejected stale update and a lock release. The display omits the temporary socket argument and prints selected response fields only. See [the captured demo](demo.mp4) and [preview](demo.png).

## If the daemon cannot start

The foreground daemon reports expected state-directory and Unix-socket startup failures on stderr and exits with code 2. The self-test exits nonzero if its disposable daemon cannot start. The messages do not include the failing path or child stderr; inspect your own configuration locally.

| Diagnostic | Recovery |
| --- | --- |
| cannot prepare state directory | Choose a short new directory below a writable parent that you own. Ensure it is not a child of an ordinary file. |
| invalid state directory marker | Preserve the original directory for inspection; do not delete or edit the marker to bypass validation. Use a new private directory for a demo. |
| cannot create or bind Unix socket | Check that the Linux environment permits AF_UNIX sockets and that the path is short enough. Restricted sandboxes may block socket creation. |
| socket path already exists | Check whether another instance owns it. Do not remove it blindly; use a new directory for an isolated demo. |
| self-test daemon exited / socket not ready | Run the daemon manually with a new private temporary directory to see its diagnostic; do not reuse production state. |

## Install and use manually

Follow the installation and two-terminal example in [README](../README.md). For a task call, read `status` first and use its current epoch. Use distinct actor labels for the builder and reviewer.

| Situation | What to do |
| --- | --- |
| LOCK_HELD | Inspect status and wait or choose different work; do not force-release someone else's lock. |
| STALE_EPOCH | Read current status and coordinate with the active baton holder before retrying. |
| BATON_LEASE_EXPIRED | Coordinate a new baton take using the observed epoch. |
| LOCK_LEASE_EXPIRED | Explicitly acquire again if appropriate. |
| SERVICE_UNAVAILABLE | Check the daemon and current state before retrying any mutation. |

Run `python3 -I -B zp9-coord --help` and append a subcommand with `--help` for available options.

See [SECURITY.md](../SECURITY.md) for the trust boundary. Never point public examples at an installed or production database.
