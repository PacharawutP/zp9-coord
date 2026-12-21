# Security and scope

This candidate is for a trusted local Linux account. Do not expose its socket over TCP, mount it into untrusted containers, or share its runtime directory with untrusted OS users. An agent name is a workflow label, not an authenticated identity. Processes running under the authorized OS UID share the same authority; independent-review checks do not create an identity boundary between those processes. SQLite audit rows are operational history, not a tamper-resistant security log. Advisory resource leases do not enforce filesystem permissions or prevent changes made outside the coordinator.

Use fresh state and export directories owned by the developer account. Do not point the candidate at a production database or export directory. Exported snapshots and database files may contain project names and workflow details; they are not release assets.

Use GitHub private vulnerability reporting if enabled. If unavailable, open a nonsensitive issue requesting a private reporting channel; do not post vulnerability details, credentials or private snapshots publicly. This project has no guaranteed response SLA.
