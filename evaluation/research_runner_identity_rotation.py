"""Explicit same-principal certificate rollover for research-runner identities.

This opt-in registry preserves historical certificate rows while enforcing one
active certificate per SPIFFE principal. Signing-key rotation is deliberately
not included: the receipt store's trust keys are pinned at construction.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
from contextlib import closing

from evaluation.research_runner_receipt_ingress import (
    AuthenticatedResearchRunnerPeer,
    SQLiteResearchRunnerIdentityRegistry,
)


class RotatingSQLiteResearchRunnerIdentityRegistry(SQLiteResearchRunnerIdentityRegistry):
    """SQLite registry supporting atomic certificate replacement for one principal."""

    def __init__(self, database_path):
        super().__init__(database_path)
        self._migrate_active_spiffe_constraint()

    def _migrate_active_spiffe_constraint(self) -> None:
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                indexes = db.execute(
                    "PRAGMA index_list(research_runner_identities)"
                ).fetchall()
                has_active_unique = False
                for index in indexes:
                    if not index["unique"]:
                        continue
                    columns = [
                        row["name"] for row in db.execute(
                            "PRAGMA index_info(" + '"' + index["name"].replace('"', '""') + '"' + ")"
                        ).fetchall()
                    ]
                    sql_row = db.execute(
                        "SELECT sql FROM sqlite_master WHERE type='index' AND name=?",
                        (index["name"],),
                    ).fetchone()
                    if columns == ["spiffe_id"] and sql_row and "WHERE active=1" in (sql_row["sql"] or ""):
                        has_active_unique = True
                        break
                if not has_active_unique:
                    # Refuse a destructive rebuild if another table references
                    # this registry. The current schema has no inbound FKs.
                    for table in db.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                    ).fetchall():
                        for fk in db.execute(
                            "PRAGMA foreign_key_list(\"" + table["name"].replace('"', '""') + "\")"
                        ).fetchall():
                            if fk["table"] == "research_runner_identities":
                                raise RuntimeError("runner_identity_registry_has_referencing_foreign_key")
                    db.execute("""
                        CREATE TABLE research_runner_identities_rollover_new (
                            certificate_sha256 TEXT PRIMARY KEY,
                            spiffe_id TEXT NOT NULL,
                            owner_id TEXT NOT NULL,
                            runner_id TEXT NOT NULL,
                            key_id TEXT NOT NULL,
                            active INTEGER NOT NULL CHECK(active IN (0,1)),
                            created_at_unix INTEGER NOT NULL,
                            revoked_at_unix INTEGER
                        )
                    """)
                    db.execute("""
                        INSERT INTO research_runner_identities_rollover_new
                        (certificate_sha256,spiffe_id,owner_id,runner_id,key_id,active,created_at_unix,revoked_at_unix)
                        SELECT certificate_sha256,spiffe_id,owner_id,runner_id,key_id,active,created_at_unix,revoked_at_unix
                        FROM research_runner_identities
                    """)
                    db.execute("DROP TABLE research_runner_identities")
                    db.execute(
                        "ALTER TABLE research_runner_identities_rollover_new "
                        "RENAME TO research_runner_identities"
                    )
                    db.execute("""
                        CREATE UNIQUE INDEX idx_research_runner_identities_active_spiffe
                        ON research_runner_identities(spiffe_id) WHERE active=1
                    """)
                db.commit()
            except Exception:
                db.rollback()
                raise

    @staticmethod
    def _verify_chain(db: sqlite3.Connection) -> None:
        previous_digest = "0" * 64
        rows = db.execute(
            "SELECT * FROM research_runner_identity_events ORDER BY event_id"
        ).fetchall()
        for row in rows:
            if not row["event_digest"] or not row["previous_event_digest"]:
                raise RuntimeError("research_runner_identity_audit_chain_has_legacy_gap")
            if row["previous_event_digest"] != previous_digest:
                raise RuntimeError("research_runner_identity_audit_chain_link_invalid")
            event = {
                "certificate_sha256": row["certificate_sha256"],
                "spiffe_id": row["spiffe_id"], "owner_id": row["owner_id"],
                "runner_id": row["runner_id"], "key_id": row["key_id"],
                "action": row["action"], "occurred_at_unix": row["occurred_at_unix"],
                "previous_event_digest": row["previous_event_digest"],
            }
            canonical = json.dumps(
                event, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
            ).encode("ascii")
            if not hmac.compare_digest(hashlib.sha256(canonical).hexdigest(), row["event_digest"]):
                raise RuntimeError("research_runner_identity_audit_event_digest_invalid")
            previous_digest = row["event_digest"]

    def rotate(
        self, *, old_certificate_sha256: str, new_certificate_sha256: str,
        spiffe_id: str, owner_id: str, runner_id: str, key_id: str, now_unix: int,
    ) -> None:
        """Atomically revoke one certificate and register its same-principal replacement.

        The owner, runner, SPIFFE principal, and signing key must remain fixed.
        Signing-key changes require a separate trusted-key rollout.
        """
        old_peer = AuthenticatedResearchRunnerPeer(old_certificate_sha256, spiffe_id)
        new_peer = AuthenticatedResearchRunnerPeer(new_certificate_sha256, spiffe_id)
        if old_peer.certificate_sha256 == new_peer.certificate_sha256:
            raise ValueError("research_runner_rotation_requires_new_certificate")
        if any(type(value) is not str or not value for value in (owner_id, runner_id, key_id)):
            raise ValueError("research_runner_rotation_identity_invalid")
        if type(now_unix) is not int or now_unix < 0:
            raise ValueError("research_runner_registry_timestamp_invalid")

        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self._verify_chain(db)
                old = db.execute(
                    """SELECT certificate_sha256,spiffe_id,owner_id,runner_id,key_id,active,created_at_unix
                    FROM research_runner_identities WHERE certificate_sha256=?""",
                    (old_peer.certificate_sha256,),
                ).fetchone()
                if old is None or not old["active"]:
                    raise KeyError("active_research_runner_identity_not_found")
                if (old["spiffe_id"], old["owner_id"], old["runner_id"], old["key_id"]) != (
                    spiffe_id, owner_id, runner_id, key_id,
                ):
                    raise PermissionError("research_runner_rotation_principal_mismatch")
                if now_unix < old["created_at_unix"]:
                    raise ValueError("research_runner_rotation_precedes_registration")
                latest_principal_event = db.execute(
                    """SELECT action,occurred_at_unix,spiffe_id,owner_id,runner_id,key_id
                    FROM research_runner_identity_events WHERE spiffe_id=?
                    ORDER BY event_id DESC LIMIT 1""",
                    (spiffe_id,),
                ).fetchone()
                if (latest_principal_event is None
                        or latest_principal_event["action"] != "registered"
                        or (latest_principal_event["spiffe_id"], latest_principal_event["owner_id"],
                            latest_principal_event["runner_id"], latest_principal_event["key_id"])
                        != (spiffe_id, owner_id, runner_id, key_id)):
                    raise RuntimeError("research_runner_rotation_audit_state_mismatch")
                if now_unix < latest_principal_event["occurred_at_unix"]:
                    raise ValueError("research_runner_rotation_precedes_latest_principal_event")
                if db.execute(
                    "SELECT 1 FROM research_runner_identity_events WHERE certificate_sha256=?",
                    (new_peer.certificate_sha256,),
                ).fetchone():
                    raise ValueError("research_runner_replacement_certificate_already_seen")
                if db.execute(
                    "SELECT 1 FROM research_runner_identities WHERE certificate_sha256=?",
                    (new_peer.certificate_sha256,),
                ).fetchone():
                    raise ValueError("research_runner_replacement_certificate_already_seen")

                changed = db.execute(
                    """UPDATE research_runner_identities SET active=0,revoked_at_unix=?
                    WHERE certificate_sha256=? AND active=1""",
                    (now_unix, old_peer.certificate_sha256),
                ).rowcount
                if changed != 1:
                    raise KeyError("active_research_runner_identity_not_found")
                db.execute(
                    """INSERT INTO research_runner_identities
                    (certificate_sha256,spiffe_id,owner_id,runner_id,key_id,active,created_at_unix)
                    VALUES (?,?,?,?,?,1,?)""",
                    (new_peer.certificate_sha256, spiffe_id, owner_id, runner_id, key_id, now_unix),
                )
                self._append_identity_event(
                    db, certificate_sha256=old_peer.certificate_sha256,
                    spiffe_id=spiffe_id, owner_id=owner_id, runner_id=runner_id,
                    key_id=key_id, action="revoked", occurred_at_unix=now_unix,
                )
                self._append_identity_event(
                    db, certificate_sha256=new_peer.certificate_sha256,
                    spiffe_id=spiffe_id, owner_id=owner_id, runner_id=runner_id,
                    key_id=key_id, action="registered", occurred_at_unix=now_unix,
                )
                db.commit()
            except Exception:
                db.rollback()
                raise
