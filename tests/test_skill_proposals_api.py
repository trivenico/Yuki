"""HTTP tests for the authenticated skill proposal API."""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from api.skill_proposals import AuthenticatedSkillProposalAPI
from core.auth import BuiltInAuthService
from core.authorized_skill_proposals import AuthorizedSkillProposalService
from core.skill_improvement_proposals import SkillImprovementProposalStore


class _Downstream:
    async def __call__(self, scope, receive, send):
        body = b"downstream"
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": body})


class AuthenticatedSkillProposalAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite3"), password_iterations=100_000)
        self.admin = self.auth.bootstrap_admin("admin-user", "admin-password-123")
        self.user = self.auth.create_account("regular-user", "regular-password-123")
        self.admin_session = self.auth.authenticate("admin-user", "admin-password-123")
        self.user_session = self.auth.authenticate("regular-user", "regular-password-123")
        self.store = SkillImprovementProposalStore(root / "proposals.sqlite3")
        self.service = AuthorizedSkillProposalService(self.auth, self.store)
        self.api = AuthenticatedSkillProposalAPI(_Downstream(), self.service)
        self.payload = {
            "skill_name": "research_helper",
            "base_manifest_sha256": "1" * 64,
            "proposed_artifact_sha256": "2" * 64,
            "version": 1,
            "rationale": "reliability",
            "evidence": [{"kind": "test", "sha256": "3" * 64}],
        }

    def request(self, method, path, *, token=None, body=None, raw=None, query=b""):
        async def invoke():
            messages = []
            if raw is not None:
                payload = raw
            elif body is not None:
                payload = json.dumps(body).encode()
            else:
                payload = b""
            sent = False

            async def receive():
                nonlocal sent
                if sent:
                    return {"type": "http.request", "body": b"", "more_body": False}
                sent = True
                return {"type": "http.request", "body": payload, "more_body": False}

            headers = []
            if token is not None:
                headers.append((b"authorization", ("Bearer " + token).encode()))
            async def send(message):
                messages.append(message)

            await self.api(
                {"type": "http", "method": method, "path": path,
                 "query_string": query, "headers": headers},
                receive, send,
            )
            start = next((m for m in messages if m["type"] == "http.response.start"), None)
            response = next((m for m in messages if m["type"] == "http.response.body"), None)
            return start, response
        return asyncio.run(invoke())

    def decode(self, response):
        return json.loads(response[1]["body"])

    def test_submit_and_owner_scoped_read(self):
        start, response = self.request(
            "POST", "/v1/skill-proposals", token=self.user_session.token, body=self.payload,
        )
        self.assertEqual(start["status"], 201)
        proposal = self.decode((start, response))["proposal"]
        proposal_id = proposal["proposal_id"]
        self.assertEqual(proposal["owner_id"], self.user.user_id)
        own = self.request("GET", "/v1/skill-proposals/" + proposal_id, token=self.user_session.token)
        self.assertEqual(own[0]["status"], 200)
        other = self.request("GET", "/v1/skill-proposals/" + proposal_id, token=self.admin_session.token)
        self.assertEqual(other[0]["status"], 404)

    def test_unauthenticated_and_least_privileged_review_denied(self):
        missing = self.request("GET", "/v1/skill-proposals")
        self.assertEqual(missing[0]["status"], 401)
        created = self.request("POST", "/v1/skill-proposals", token=self.user_session.token, body=self.payload)
        proposal = self.decode(created)["proposal"]
        denied = self.request(
            "POST", f"/v1/skill-proposals/owners/{self.user.user_id}/{proposal['proposal_id']}/review",
            token=self.user_session.token,
            body={"decision": "approved", "review_evidence_sha256": "4" * 64},
        )
        self.assertEqual(denied[0]["status"], 403)

    def test_admin_can_independently_review_but_actor_is_not_client_supplied(self):
        created = self.request("POST", "/v1/skill-proposals", token=self.user_session.token, body=self.payload)
        proposal = self.decode(created)["proposal"]
        approved = self.request(
            "POST", f"/v1/skill-proposals/owners/{self.user.user_id}/{proposal['proposal_id']}/review",
            token=self.admin_session.token,
            body={"decision": "approved", "review_evidence_sha256": "4" * 64},
        )
        self.assertEqual(approved[0]["status"], 200)
        self.assertEqual(self.decode(approved)["proposal"]["reviewer_id"], self.admin.user_id)

    def test_duplicate_json_keys_and_unknown_fields_rejected(self):
        duplicate = self.request(
            "POST", "/v1/skill-proposals", token=self.user_session.token,
            raw=b'{"skill_name":"a","skill_name":"b"}',
        )
        self.assertEqual(duplicate[0]["status"], 400)
        spoofed = dict(self.payload, owner_id="victim", author_id="victim")
        response = self.request("POST", "/v1/skill-proposals", token=self.user_session.token, body=spoofed)
        self.assertEqual(response[0]["status"], 400)

    def test_prefix_lookalike_delegates_and_revoked_session_fails(self):
        downstream = self.request("GET", "/v1/skill-proposals-evil")
        self.assertEqual(downstream[0]["status"], 200)
        self.auth.revoke_session(self.user_session.token)
        revoked = self.request("GET", "/v1/skill-proposals", token=self.user_session.token)
        self.assertEqual(revoked[0]["status"], 401)

    def test_rollback_route_fails_closed_without_registry_revocation(self):
        created = self.request(
            "POST", "/v1/skill-proposals", token=self.user_session.token,
            body=self.payload,
        )
        proposal = self.decode(created)["proposal"]
        approved = self.request(
            "POST",
            f"/v1/skill-proposals/owners/{self.user.user_id}/{proposal['proposal_id']}/review",
            token=self.admin_session.token,
            body={"decision": "approved", "review_evidence_sha256": "4" * 64},
        )
        self.assertEqual(approved[0]["status"], 200)
        rollback = self.request(
            "POST",
            f"/v1/skill-proposals/owners/{self.user.user_id}/{proposal['proposal_id']}/rollback",
            token=self.admin_session.token,
            raw=b"rollback is disabled until registry revocation is implemented",
        )
        self.assertEqual(rollback[0]["status"], 409)
        self.assertEqual(
            self.store.get(
                owner_id=self.user.user_id,
                proposal_id=proposal["proposal_id"],
            )["status"],
            "approved",
        )

    def test_event_list_is_owner_scoped(self):
        created = self.request("POST", "/v1/skill-proposals", token=self.user_session.token, body=self.payload)
        proposal = self.decode(created)["proposal"]
        events = self.request(
            "GET", f"/v1/skill-proposals/{proposal['proposal_id']}/events",
            token=self.user_session.token,
        )
        self.assertEqual(events[0]["status"], 200)
        self.assertEqual(len(self.decode(events)["events"]), 1)


if __name__ == "__main__":
    unittest.main()
