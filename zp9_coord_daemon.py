#!/usr/bin/env python3
"""zp9_coord_daemon.py — Dedicated Non-Root Unix-Socket Coordination Daemon.

Local coordination for trusted clients running under the same non-root Linux UID.
Private per-user state and a credential-checked AF_UNIX socket; no TCP or system service.
"""
import argparse
import json
import os
import signal
import stat
import tempfile
import socket
import socketserver
import sqlite3
import struct
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_STATE_DIR = Path.home() / ".local" / "state" / "zp9-coord"
VALID_STATUSES = ("TODO", "IN_PROGRESS", "REVIEW", "DONE", "BLOCKED")
VALID_AVAIL = ("AVAILABLE", "BUSY", "STANDBY", "DUAL_ROLE", "QUOTA_EXHAUSTED", "OFFLINE", "UNKNOWN")

DEFAULT_ROSTER = (
    ("lead", "Primary coordinator (PM only)", "Active coordinator", "AVAILABLE", "—", "", "UNKNOWN"),
    ("worker-a", "coordinator Backup / Engineer", "Engineer", "AVAILABLE", "—", "", "UNKNOWN"),
    ("worker-b", "coordinator Backup / Engineer", "Standby", "STANDBY", "—", "", "UNKNOWN"),
    ("reviewer", "Lead Engineer / Independent QA", "Lead Engineer", "AVAILABLE", "—", "", "UNKNOWN"),
    ("builder", "Engineer / Independent QA", "Engineer", "UNKNOWN", "—", "", "UNKNOWN"),
    ("builder-a", "Engineer / Independent QA", "Engineer", "UNKNOWN", "—", "", "UNKNOWN"),
    ("builder-b", "Engineer / Independent QA", "Engineer", "UNKNOWN", "—", "", "UNKNOWN"),
)


def now_ts() -> int:
    return int(time.time())


def iso_utc(ts: int) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def peer_uid(sock: socket.socket) -> int:
    # Linux SO_PEERCRED = 17, struct ucred { pid_t pid; uid_t uid; gid_t gid; }
    creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("iII"))
    _pid, uid, _gid = struct.unpack("iII", creds)
    return uid


def connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA busy_timeout=5000")
    for suffix in ("", "-wal", "-shm"):
        fp = Path(db_path + suffix)
        if fp.exists():
            try:
                os.chmod(fp, 0o600)
            except OSError:
                pass
    return conn


def _audit(conn: sqlite3.Connection, actor: str, action: str, target: str, epoch: int, ok: bool, detail: str = "") -> None:
    conn.execute(
        "INSERT INTO audit_log (ts, actor, action, target, epoch, ok, detail) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (now_ts(), actor, action, target, epoch, 1 if ok else 0, detail[:500]),
    )


def init_schema(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        for ddl in (
            """CREATE TABLE IF NOT EXISTS baton (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                active_pm TEXT NOT NULL,
                epoch INTEGER NOT NULL,
                lease_sec INTEGER NOT NULL,
                acquired_at INTEGER NOT NULL,
                heartbeat_at INTEGER NOT NULL,
                lease_expires_at INTEGER NOT NULL,
                handoff_note TEXT NOT NULL DEFAULT '',
                last_checkpoint TEXT NOT NULL DEFAULT ''
            )""",
            """CREATE TABLE IF NOT EXISTS locks (
                lock_key TEXT PRIMARY KEY,
                lock_type TEXT NOT NULL CHECK (lock_type IN ('task', 'resource')),
                project TEXT NOT NULL DEFAULT 'example',
                owner TEXT NOT NULL,
                epoch INTEGER NOT NULL,
                purpose TEXT NOT NULL DEFAULT '',
                acquired_at INTEGER NOT NULL,
                heartbeat_at INTEGER NOT NULL,
                lease_expires_at INTEGER NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS tasks (
                task_id TEXT PRIMARY KEY,
                project TEXT NOT NULL,
                title TEXT NOT NULL,
                status TEXT NOT NULL,
                owner TEXT NOT NULL DEFAULT '',
                qa_owner TEXT NOT NULL DEFAULT '',
                priority TEXT NOT NULL DEFAULT 'P2',
                checkpoint TEXT NOT NULL DEFAULT '',
                updated_at INTEGER NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS agents (
                agent_id TEXT PRIMARY KEY,
                primary_role TEXT NOT NULL,
                current_role TEXT NOT NULL,
                availability TEXT NOT NULL,
                current_task TEXT NOT NULL DEFAULT '—',
                dual_role_task_id TEXT NOT NULL DEFAULT '',
                reset_eta TEXT NOT NULL DEFAULT 'UNKNOWN',
                updated_at INTEGER NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                target TEXT NOT NULL,
                epoch INTEGER NOT NULL,
                ok INTEGER NOT NULL,
                detail TEXT NOT NULL DEFAULT ''
            )""",
        ):
            conn.execute(ddl)

        t = now_ts()
        if conn.execute("SELECT epoch FROM baton WHERE id = 1").fetchone() is None:
            conn.execute(
                "INSERT INTO baton VALUES (1, 'lead', 1, 86400, ?, ?, ?, 'Primary coordinator initialized (local coordinator)', '')",
                (t, t, t + 86400),
            )
            _audit(conn, "system", "init", "baton", 1, True, "Initialized epoch=1 active_pm=lead")

        for ag in DEFAULT_ROSTER:
            conn.execute(
                """INSERT OR IGNORE INTO agents
                   (agent_id, primary_role, current_role, availability, current_task, dual_role_task_id, reset_eta, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (*ag, t),
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=str(path.parent), prefix=".snapshot-", mode="w",
                                     encoding="utf-8", delete=False) as handle:
        tmp = Path(handle.name)
        try:
            handle.write(text)
            handle.flush()
            os.replace(str(tmp), str(path))
        finally:
            if tmp.exists():
                tmp.unlink()


def _atomic_write_json(path: Path, data: dict) -> None:
    _atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def export_snapshots(conn: sqlite3.Connection, shared_dir: str) -> None:
    if not shared_dir:
        return
    sdir = Path(shared_dir)
    cdir = sdir / "coordination"
    t = now_ts()

    b = dict(conn.execute("SELECT * FROM baton WHERE id = 1").fetchone())
    b["acquired_at_utc"] = iso_utc(b["acquired_at"])
    b["heartbeat_at_utc"] = iso_utc(b["heartbeat_at"])
    b["lease_expires_at_utc"] = iso_utc(b["lease_expires_at"])
    b["lease_expired"] = b["lease_expires_at"] <= t
    b["generated_at_utc"] = iso_utc(t)
    _atomic_write_json(cdir / "ACTIVE_PM.json", b)

    locks = []
    for r in conn.execute("SELECT * FROM locks ORDER BY lock_key").fetchall():
        d = dict(r)
        d["acquired_at_utc"] = iso_utc(d["acquired_at"])
        d["heartbeat_at_utc"] = iso_utc(d["heartbeat_at"])
        d["lease_expires_at_utc"] = iso_utc(d["lease_expires_at"])
        d["expired"] = d["lease_expires_at"] <= t
        locks.append(d)
    _atomic_write_json(cdir / "LOCKS.json", {"generated_at_utc": iso_utc(t), "count": len(locks), "locks": locks})

    agents = []
    for r in conn.execute("SELECT * FROM agents ORDER BY agent_id").fetchall():
        d = dict(r)
        d["updated_at_utc"] = iso_utc(d["updated_at"])
        agents.append(d)
    _atomic_write_json(cdir / "TEAM_STATUS.json", {"generated_at_utc": iso_utc(t), "active_pm": b["active_pm"], "epoch": b["epoch"], "agents": agents})

    md_lines = [
        "# TEAM_STATUS (Auto-Generated by zp9-coord.service from SQLite)",
        "",
        f"- **Updated:** `{iso_utc(t)}`",
        f"- **Active coordinator:** `{b['active_pm']}` (Baton Epoch: `{b['epoch']}`)",
        "- **Rule:** Do NOT edit this file directly; update via `zp9-coord agent-set`.",
        "",
        "| Agent | Primary Role | Current Role | Availability | Current Task | Dual-Role Task | Reset ETA | Updated |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for a in agents:
        dt = a["dual_role_task_id"] or "—"
        md_lines.append(
            f"| `{a['agent_id']}` | {a['primary_role']} | {a['current_role']} | `{a['availability']}` | {a['current_task']} | {dt} | `{a['reset_eta']}` | `{a['updated_at_utc']}` |"
        )
    md_lines.append("")
    _atomic_write(sdir / "TEAM_STATUS.md", "\n".join(md_lines))

    audits = []
    for r in conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 50").fetchall():
        d = dict(r)
        d["ts_utc"] = iso_utc(d["ts"])
        d["ok"] = bool(d["ok"])
        audits.append(d)
    _atomic_write_json(cdir / "AUDIT_TAIL.json", {"generated_at_utc": iso_utc(t), "events": audits})


def _deny_expired(conn, row, t, actor, action, target, epoch, reason):
    # Caller holds BEGIN IMMEDIATE. An expired lease cannot authorize a write.
    if row["lease_expires_at"] > t:
        return None
    _audit(conn, actor, action, target, epoch, False, reason)
    conn.execute("COMMIT")  # Persist refusal evidence only.
    return {"ok": False, "error": reason, "current_epoch": epoch}


def handle_request(db_path: str, shared_dir: str, req: dict, uid: int) -> dict:
    cmd = req.get("cmd", "")
    a = req.get("args", {})
    if not isinstance(a, dict):
        return {"ok": False, "error": "BAD_REQUEST", "message": "args must be an object"}

    conn = connect(db_path)
    try:
        init_schema(conn)
        if cmd == "init":
            export_snapshots(conn, shared_dir)
            return {"ok": True, "initialized": True, "service_uid": os.geteuid()}

        if cmd == "export":
            export_snapshots(conn, shared_dir)
            return {"ok": True, "exported": True, "shared_dir": shared_dir}

        if cmd == "status":
            t = now_ts()
            b = dict(conn.execute("SELECT * FROM baton WHERE id = 1").fetchone())
            b["lease_expires_at_utc"] = iso_utc(b["lease_expires_at"])
            b["lease_expired"] = b["lease_expires_at"] <= t
            locks = [dict(r, expired=(r["lease_expires_at"] <= t)) for r in conn.execute("SELECT * FROM locks ORDER BY lock_key").fetchall()]
            tasks = [dict(r, updated_at_utc=iso_utc(r["updated_at"])) for r in conn.execute("SELECT * FROM tasks ORDER BY task_id").fetchall()]
            agents = [dict(r, updated_at_utc=iso_utc(r["updated_at"])) for r in conn.execute("SELECT * FROM agents ORDER BY agent_id").fetchall()]
            audits = [dict(r, ts_utc=iso_utc(r["ts"]), ok=bool(r["ok"])) for r in conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 10").fetchall()]
            return {"ok": True, "service_uid": os.geteuid(), "baton": b, "locks": locks, "tasks": tasks, "agents": agents, "recent_audit": audits}

        if cmd == "baton-take":
            actor = a["actor"]
            expect_epoch = a.get("expect_epoch")
            lease = int(a.get("lease", 86400))
            note = a.get("note", "")
            force_owner = bool(a.get("force_owner", False))
            conn.execute("BEGIN IMMEDIATE")
            t = now_ts()  # Transaction decision time, after acquiring the writer lock.
            b = conn.execute("SELECT * FROM baton WHERE id = 1").fetchone()
            cur_ep, cur_pm = b["epoch"], b["active_pm"]
            expired = b["lease_expires_at"] <= t
            if expect_epoch is not None and expect_epoch != cur_ep:
                _audit(conn, actor, "baton_take", "baton", cur_ep, False, f"uid={uid} STALE_EPOCH expected={expect_epoch} actual={cur_ep}")
                conn.execute("COMMIT")
                return {"ok": False, "error": "STALE_EPOCH", "message": f"Expected epoch {expect_epoch}, live epoch is {cur_ep}", "current_epoch": cur_ep, "active_pm": cur_pm}
            if not force_owner and not expired and cur_pm != actor and expect_epoch is None:
                _audit(conn, actor, "baton_take", "baton", cur_ep, False, f"uid={uid} BATON_ACTIVE held_by={cur_pm}")
                conn.execute("COMMIT")
                return {"ok": False, "error": "BATON_ACTIVE", "message": f"Baton held by {cur_pm}; pass --expect-epoch {cur_ep} or --force-owner", "current_epoch": cur_ep, "active_pm": cur_pm}
            new_ep = cur_ep + 1
            conn.execute(
                "UPDATE baton SET active_pm=?, epoch=?, lease_sec=?, acquired_at=?, heartbeat_at=?, lease_expires_at=?, handoff_note=? WHERE id=1",
                (actor, new_ep, lease, t, t, t + lease, note),
            )
            _audit(conn, actor, "baton_take", "baton", new_ep, True, f"uid={uid} from={cur_pm} prev_epoch={cur_ep} expired={expired} note={note}")
            conn.execute("COMMIT")
            export_snapshots(conn, shared_dir)
            return {"ok": True, "active_pm": actor, "epoch": new_ep, "lease_expires_at_utc": iso_utc(t + lease)}

        if cmd == "baton-heartbeat":
            actor = a["actor"]
            epoch = int(a["epoch"])
            lease = int(a.get("lease", 86400))
            cp = a.get("checkpoint")
            conn.execute("BEGIN IMMEDIATE")
            t = now_ts()  # Transaction decision time, after acquiring the writer lock.
            b = conn.execute("SELECT * FROM baton WHERE id = 1").fetchone()
            if b["epoch"] != epoch or b["active_pm"] != actor:
                _audit(conn, actor, "baton_heartbeat", "baton", b["epoch"], False, f"uid={uid} STALE_EPOCH ep={epoch}")
                conn.execute("COMMIT")
                return {"ok": False, "error": "STALE_EPOCH", "message": f"Baton mismatch: live is {b['active_pm']} (epoch {b['epoch']})", "current_epoch": b["epoch"], "active_pm": b["active_pm"]}
            denied = _deny_expired(conn, b, t, actor, "baton_heartbeat", "baton", epoch, "BATON_LEASE_EXPIRED")
            if denied:
                return denied
            new_cp = cp if cp is not None else b["last_checkpoint"]
            conn.execute("UPDATE baton SET heartbeat_at=?, lease_sec=?, lease_expires_at=?, last_checkpoint=? WHERE id=1", (t, lease, t + lease, new_cp))
            _audit(conn, actor, "baton_heartbeat", "baton", epoch, True, f"uid={uid} checkpoint={new_cp[:120]}")
            conn.execute("COMMIT")
            export_snapshots(conn, shared_dir)
            return {"ok": True, "active_pm": actor, "epoch": epoch, "lease_expires_at_utc": iso_utc(t + lease)}

        if cmd == "lock-acquire":
            key = a["key"]
            ltype = a["type"]
            actor = a["actor"]
            project = a.get("project", "example")
            epoch = a.get("epoch")
            lease = int(a.get("lease", 1800))
            purpose = a.get("purpose", "")
            reclaimed = False
            conn.execute("BEGIN IMMEDIATE")
            t = now_ts()  # Transaction decision time, after acquiring the writer lock.
            b = conn.execute("SELECT epoch, lease_expires_at FROM baton WHERE id = 1").fetchone()
            cur_ep = b["epoch"]
            if epoch is not None and int(epoch) != cur_ep:
                _audit(conn, actor, "lock_acquire", key, cur_ep, False, f"uid={uid} STALE_EPOCH given={epoch}")
                conn.execute("COMMIT")
                return {"ok": False, "error": "STALE_EPOCH", "message": f"Stale epoch {epoch}; live epoch is {cur_ep}", "current_epoch": cur_ep}
            if epoch is not None:
                denied = _deny_expired(conn, b, t, actor, "lock_acquire", key, cur_ep, "BATON_LEASE_EXPIRED")
                if denied:
                    return denied
            row = conn.execute("SELECT * FROM locks WHERE lock_key = ?", (key,)).fetchone()
            if row is not None:
                if row["lease_expires_at"] > t and row["owner"] != actor:
                    _audit(conn, actor, "lock_acquire", key, cur_ep, False, f"uid={uid} LOCK_HELD by={row['owner']}")
                    conn.execute("COMMIT")
                    return {"ok": False, "error": "LOCK_HELD", "message": f"Lock {key} held by {row['owner']}", "owner": row["owner"]}
                if row["lease_expires_at"] <= t:
                    reclaimed = True
            conn.execute(
                """INSERT INTO locks (lock_key, lock_type, project, owner, epoch, purpose, acquired_at, heartbeat_at, lease_expires_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(lock_key) DO UPDATE SET
                     lock_type=excluded.lock_type, project=excluded.project, owner=excluded.owner,
                     epoch=excluded.epoch, purpose=excluded.purpose, acquired_at=excluded.acquired_at,
                     heartbeat_at=excluded.heartbeat_at, lease_expires_at=excluded.lease_expires_at""",
                (key, ltype, project, actor, cur_ep, purpose, t, t, t + lease),
            )
            _audit(conn, actor, "lock_acquire", key, cur_ep, True, f"uid={uid} " + ("LOCK_EXPIRED_RECLAIMED " if reclaimed else "") + purpose)
            conn.execute("COMMIT")
            export_snapshots(conn, shared_dir)
            return {"ok": True, "lock_key": key, "owner": actor, "epoch": cur_ep, "reclaimed_expired": reclaimed, "lease_expires_at_utc": iso_utc(t + lease)}

        if cmd == "lock-heartbeat":
            key, actor, lease = a["key"], a["actor"], int(a.get("lease", 1800))
            conn.execute("BEGIN IMMEDIATE")
            t = now_ts()  # Transaction decision time, after acquiring the writer lock.
            cur_ep = conn.execute("SELECT epoch FROM baton WHERE id = 1").fetchone()["epoch"]
            row = conn.execute("SELECT * FROM locks WHERE lock_key = ?", (key,)).fetchone()
            if row is None or row["owner"] != actor:
                _audit(conn, actor, "lock_heartbeat", key, cur_ep, False, f"uid={uid} NOT_LOCK_OWNER")
                conn.execute("COMMIT")
                return {"ok": False, "error": "NOT_LOCK_OWNER", "message": f"Lock {key} not owned by {actor}"}
            denied = _deny_expired(conn, row, t, actor, "lock_heartbeat", key, cur_ep, "LOCK_LEASE_EXPIRED")
            if denied:
                return denied
            conn.execute("UPDATE locks SET heartbeat_at=?, lease_expires_at=? WHERE lock_key=?", (t, t + lease, key))
            _audit(conn, actor, "lock_heartbeat", key, cur_ep, True, f"uid={uid} extended_sec={lease}")
            conn.execute("COMMIT")
            export_snapshots(conn, shared_dir)
            return {"ok": True, "lock_key": key, "owner": actor, "lease_expires_at_utc": iso_utc(t + lease)}

        if cmd == "lock-release":
            key, actor, force = a["key"], a["actor"], bool(a.get("force", False))
            conn.execute("BEGIN IMMEDIATE")
            t = now_ts()  # Transaction decision time, after acquiring the writer lock.
            cur_ep = conn.execute("SELECT epoch FROM baton WHERE id = 1").fetchone()["epoch"]
            row = conn.execute("SELECT * FROM locks WHERE lock_key = ?", (key,)).fetchone()
            if row is None:
                conn.execute("COMMIT")
                return {"ok": True, "lock_key": key, "released": False, "note": "already_free"}
            if not force and row["owner"] != actor:
                _audit(conn, actor, "lock_release", key, cur_ep, False, f"uid={uid} NOT_LOCK_OWNER owner={row['owner']}")
                conn.execute("COMMIT")
                return {"ok": False, "error": "NOT_LOCK_OWNER", "message": f"Lock {key} owned by {row['owner']}"}
            if not force:
                denied = _deny_expired(conn, row, t, actor, "lock_release", key, cur_ep, "LOCK_LEASE_EXPIRED")
                if denied:
                    return denied
            conn.execute("DELETE FROM locks WHERE lock_key = ?", (key,))
            _audit(conn, actor, "lock_release", key, cur_ep, True, f"uid={uid} force={force}")
            conn.execute("COMMIT")
            export_snapshots(conn, shared_dir)
            return {"ok": True, "lock_key": key, "released": True}

        if cmd == "agent-set":
            agent = a["agent"]
            avail = a.get("availability")
            if avail and avail not in VALID_AVAIL:
                return {"ok": False, "error": "INVALID_AVAILABILITY", "message": f"Availability must be one of {VALID_AVAIL}"}
            actor = a.get("actor", "system")
            conn.execute("BEGIN IMMEDIATE")
            t = now_ts()  # Transaction decision time, after acquiring the writer lock.
            cur_ep = conn.execute("SELECT epoch FROM baton WHERE id = 1").fetchone()["epoch"]
            row = conn.execute("SELECT * FROM agents WHERE agent_id = ?", (agent,)).fetchone()
            primary = a.get("primary_role") or (row["primary_role"] if row else "Engineer / Independent QA")
            role = a.get("role") or (row["current_role"] if row else "Engineer")
            avail_val = avail or (row["availability"] if row else "UNKNOWN")
            task = a["task"] if a.get("task") is not None else (row["current_task"] if row else "—")
            dual_task = a["dual_task"] if a.get("dual_task") is not None else (row["dual_role_task_id"] if row else "")
            reset_eta = a["reset_eta"] if a.get("reset_eta") is not None else (row["reset_eta"] if row else "UNKNOWN")
            if not reset_eta:
                reset_eta = "UNKNOWN"
            if avail_val == "DUAL_ROLE" and not dual_task:
                _audit(conn, actor, "agent_set", agent, cur_ep, False, f"uid={uid} DUAL_ROLE_TASK_ID_REQUIRED")
                conn.execute("COMMIT")
                return {"ok": False, "error": "DUAL_ROLE_TASK_ID_REQUIRED", "message": "DUAL_ROLE requires --dual-task <TASK_ID>"}
            if avail_val != "DUAL_ROLE":
                dual_task = ""
            conn.execute(
                """INSERT INTO agents (agent_id, primary_role, current_role, availability, current_task, dual_role_task_id, reset_eta, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(agent_id) DO UPDATE SET
                     primary_role=excluded.primary_role, current_role=excluded.current_role,
                     availability=excluded.availability, current_task=excluded.current_task,
                     dual_role_task_id=excluded.dual_role_task_id, reset_eta=excluded.reset_eta,
                     updated_at=excluded.updated_at""",
                (agent, primary, role, avail_val, task, dual_task, reset_eta, t),
            )
            _audit(conn, actor, "agent_set", agent, cur_ep, True, f"uid={uid} role={role} avail={avail_val} task={task} dual={dual_task} eta={reset_eta}")
            conn.execute("COMMIT")
            export_snapshots(conn, shared_dir)
            return {"ok": True, "agent_id": agent, "current_role": role, "availability": avail_val, "dual_role_task_id": dual_task, "reset_eta": reset_eta}

        if cmd == "task-upsert":
            status = a["status"]
            if status not in VALID_STATUSES:
                return {"ok": False, "error": "INVALID_STATUS", "message": f"Status must be one of {VALID_STATUSES}"}
            tid, project, title = a["id"], a["project"], a["title"]
            actor, epoch = a["actor"], int(a["epoch"])
            owner, qa = a.get("owner", ""), a.get("qa", "")
            priority, cp, trivial = a.get("priority", "P2"), a.get("checkpoint", ""), bool(a.get("trivial", False))
            conn.execute("BEGIN IMMEDIATE")
            t = now_ts()  # Transaction decision time, after acquiring the writer lock.
            b = conn.execute("SELECT active_pm, epoch, lease_expires_at FROM baton WHERE id = 1").fetchone()
            cur_ep = b["epoch"]
            if epoch != cur_ep:
                _audit(conn, actor, "task_upsert", tid, cur_ep, False, f"uid={uid} STALE_EPOCH given={epoch}")
                conn.execute("COMMIT")
                return {"ok": False, "error": "STALE_EPOCH", "message": f"Stale epoch {epoch}; live epoch is {cur_ep}", "current_epoch": cur_ep, "active_pm": b["active_pm"]}
            denied = _deny_expired(conn, b, t, actor, "task_upsert", tid, cur_ep, "BATON_LEASE_EXPIRED")
            if denied:
                return denied
            if status == "DONE" and not trivial:
                if not qa or (owner and qa == owner) or (owner and actor == owner and qa == actor):
                    _audit(conn, actor, "task_upsert", tid, cur_ep, False, f"uid={uid} INDEPENDENT_QA_REQUIRED owner={owner} qa={qa}")
                    conn.execute("COMMIT")
                    return {"ok": False, "error": "INDEPENDENT_QA_REQUIRED", "message": "Independent QA required (qa != owner) before marking DONE"}
            conn.execute(
                """INSERT INTO tasks (task_id, project, title, status, owner, qa_owner, priority, checkpoint, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(task_id) DO UPDATE SET
                     project=excluded.project, title=excluded.title, status=excluded.status,
                     owner=excluded.owner, qa_owner=excluded.qa_owner, priority=excluded.priority,
                     checkpoint=excluded.checkpoint, updated_at=excluded.updated_at""",
                (tid, project, title, status, owner, qa, priority, cp, t),
            )
            _audit(conn, actor, "task_upsert", tid, cur_ep, True, f"uid={uid} project={project} status={status} owner={owner} qa={qa}")
            conn.execute("COMMIT")
            export_snapshots(conn, shared_dir)
            return {"ok": True, "task_id": tid, "project": project, "status": status, "epoch": cur_ep}

        if cmd == "checkpoint":
            tid, actor, text = a["id"], a["actor"], a["text"]
            conn.execute("BEGIN IMMEDIATE")
            t = now_ts()  # Transaction decision time, after acquiring the writer lock.
            b = conn.execute("SELECT epoch, lease_expires_at FROM baton WHERE id = 1").fetchone()
            cur_ep = b["epoch"]
            denied = _deny_expired(conn, b, t, actor, "checkpoint", tid, cur_ep, "BATON_LEASE_EXPIRED")
            if denied:
                return denied
            row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (tid,)).fetchone()
            if row is None:
                conn.execute("COMMIT")
                return {"ok": False, "error": "TASK_NOT_FOUND", "message": f"Task {tid} not found"}
            conn.execute("UPDATE tasks SET checkpoint=?, updated_at=? WHERE task_id=?", (text, t, tid))
            _audit(conn, actor, "checkpoint", tid, cur_ep, True, f"uid={uid} {text[:200]}")
            conn.execute("COMMIT")
            export_snapshots(conn, shared_dir)
            return {"ok": True, "task_id": tid, "checkpoint": text, "updated_at_utc": iso_utc(t)}

        return {"ok": False, "error": "UNKNOWN_CMD", "message": f"Unknown command: {cmd}"}
    except Exception as exc:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        return {"ok": False, "error": "INTERNAL_ERROR", "message": str(exc)}
    finally:
        conn.close()


class CoordServer(socketserver.UnixStreamServer):
    allow_reuse_address = True

    def __init__(self, sock_path: str, db_path: str, shared_dir: str, allowed_uids: frozenset):
        self.db_path = db_path
        self.shared_dir = shared_dir
        self.allowed_uids = allowed_uids
        super().__init__(sock_path, CoordHandler)


class CoordHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        uid = peer_uid(self.connection)
        if uid not in self.server.allowed_uids:
            resp = {"ok": False, "error": "PEER_DENIED", "message": f"UID {uid} is not authorized"}
            self.wfile.write((json.dumps(resp) + "\n").encode("utf-8"))
            return
        self.connection.settimeout(5.0)
        raw = self.rfile.readline(65536)
        if not raw:
            return
        try:
            req = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            resp = {"ok": False, "error": "BAD_JSON", "message": str(exc)}
        else:
            resp = (handle_request(self.server.db_path, self.server.shared_dir, req, uid)
                    if isinstance(req, dict) else {"ok": False, "error": "BAD_REQUEST"})
        self.wfile.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))


def main() -> None:
    os.umask(0o077)
    ap = argparse.ArgumentParser(prog="zp9_coord_daemon")
    ap.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR),
                    help="New or existing private state directory; never use a shared folder")
    args = ap.parse_args()
    uid = os.geteuid()
    if uid == 0 or uid != os.getuid() or not sys.platform.startswith("linux"):
        ap.error("requires Linux and a non-root, non-setuid account")
    try:
        try:
            d = Path(args.state_dir).expanduser().absolute()
        except RuntimeError:
            ap.error("cannot prepare state directory; check the home directory")
        try:
            d = Path.home().resolve() / d.relative_to(Path.home())
        except ValueError:
            pass
        try:
            resolved = d.resolve()
        except RuntimeError:  # pathlib reports a symlink loop on older Python versions.
            ap.error("state directory cannot be a symlink or contain traversal")
        if resolved != d or any(part == ".." for part in d.parts):
            ap.error("state directory cannot be a symlink or contain traversal")
        try:
            d.mkdir(mode=0o700, parents=True)
        except FileExistsError:
            pass
        else:
            # Some filesystems inherit directory ACLs despite the requested creation mode.
            d.chmod(0o700)
        info = d.lstat()
        if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700 or info.st_uid != uid:
            ap.error("state directory must be a private directory you own (0700)")
        db = d / "coordination.db"
        marker = d / ".zp9-coord-state-v1"
        if not marker.exists():
            if any(d.iterdir()):
                ap.error("refusing to initialize non-empty unmarked directory")
            with marker.open("x", encoding="ascii") as marker_file:
                marker_file.write("zp9-coord-v1\n")
        try:
            valid_marker = (not marker.is_symlink() and marker.is_file()
                            and marker.read_text(encoding="ascii") == "zp9-coord-v1\n")
        except UnicodeError:
            valid_marker = False
        if not valid_marker:
            ap.error("invalid state directory marker")
        sock_path = d / "coord.sock"
        if os.path.lexists(str(sock_path)):
            ap.error("socket path already exists; refusing to replace another instance")
        shared = d / "exports"
    except OSError:
        ap.error("cannot prepare state directory; check its parent, ownership and permissions")
    try:
        srv = CoordServer(str(sock_path), str(db), str(shared), frozenset((uid,)))
    except OSError:
        # Do not print raw OS errors or unlink a path we may not own.
        ap.error("cannot create or bind Unix socket; check AF_UNIX support, permissions and path length")
    os.chmod(sock_path, 0o600)
    # Bind exclusively before opening any persistent coordinator state.
    try:
        conn = connect(str(db))
        try:
            init_schema(conn)
            export_snapshots(conn, str(shared))
        finally:
            conn.close()
    except BaseException:
        srv.server_close()
        sock_path.unlink()
        raise

    def _stop(_sig, _frm):
        srv._BaseServer__shutdown_request = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    print(f"[zp9-coord-daemon] listening on {sock_path} uid={os.geteuid()} gid={os.getegid()}", flush=True)
    try:
        srv.serve_forever(poll_interval=0.3)
    finally:
        srv.server_close()
        if sock_path.exists():
            try:
                sock_path.unlink()
            except OSError:
                pass


if __name__ == "__main__":
    main()
