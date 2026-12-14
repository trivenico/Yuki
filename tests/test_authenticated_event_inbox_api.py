import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from api.events import AuthenticatedEventInboxAPI
from automation.event_inbox import EventInboxStore
from automation.workflow_store import WorkflowRunStore


class _App:
    async def __call__(self, scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})


class _Auth:
    def resolve_session(self, token):
        users = {
            "owner-one": SimpleNamespace(user_id="owner-one", role="user"),
            "owner-two": SimpleNamespace(user_id="owner-two", role="user"),
        }
        return users.get(token)


class AuthenticatedEventInboxAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = EventInboxStore(str(Path(self.tmp.name) / "events.sqlite"))
        self.api = AuthenticatedEventInboxAPI(_App(), _Auth(), self.store)

    def request(self, method, path, token, body=None, raw=None, query=b"", duplicate_auth=False, raw_chunks=None):
        payload = raw if raw is not None else (b"" if body is None else json.dumps(body).encode())
        chunks = raw_chunks if raw_chunks is not None else [payload]
        messages = [
            {"type": "http.request", "body": chunk, "more_body": index < len(chunks) - 1}
            for index, chunk in enumerate(chunks)
        ]
        sent = []
        async def receive():
            return messages.pop(0)
        async def send(message):
            sent.append(message)
        scope = {
            "type": "http", "method": method, "path": path,
            "query_string": query,
            "headers": ([(b"authorization", ("Bearer " + token).encode("ascii"))] * (2 if duplicate_auth else 1)),
        }
        asyncio.run(self.api(scope, receive, send))
        start = next(item for item in sent if item["type"] == "http.response.start")
        response = next(item for item in sent if item["type"] == "http.response.body")
        return start["status"], json.loads(response["body"] or b"{}")

    def test_event_ingestion_is_owner_scoped_and_uses_server_owned_definition(self):
        status, response = self.request("POST", "/v1/events", "owner-one", {
            "event_type": "task.created", "idempotency_key": "task-1",
            "payload": {"task_ref": "external-1"},
        })
        self.assertEqual(status, 202)
        event = response["event"]
        self.assertEqual(event["state"], "pending")
        self.assertIsNone(event["workflow_run_id"])
        stored = self.store.get(event["event_id"], owner_id="owner-one")
        self.assertEqual(stored["event_type"], "task.created")
        self.assertIsNone(self.store.get(event["event_id"], owner_id="owner-two"))
        self.assertEqual(self.request("GET", "/v1/events", "owner-one")[1]["events"][0]["event_id"], event["event_id"])
        self.assertEqual(self.request("GET", "/v1/events", "owner-two")[1]["events"], [])
        self.assertEqual(self.request("GET", "/v1/events/" + event["event_id"], "owner-two")[0], 404)

    def test_idempotency_and_event_type_allowlist(self):
        body = {
            "event_type": "email.received", "idempotency_key": "mail-1",
            "payload": {"message_ref": "m-1"},
        }
        first = self.request("POST", "/v1/events", "owner-one", body)
        second = self.request("POST", "/v1/events", "owner-one", body)
        self.assertEqual(first[0], 202)
        self.assertEqual(first[1]["event"]["event_id"], second[1]["event"]["event_id"])
        changed = dict(body, payload={"message_ref": "m-2"})
        self.assertEqual(self.request("POST", "/v1/events", "owner-one", changed)[0], 409)
        invalid = dict(body, event_type="arbitrary.shell.command")
        self.assertEqual(self.request("POST", "/v1/events", "owner-one", invalid)[0], 400)

    def test_every_server_allowlisted_event_type_has_a_fixed_definition(self):
        references = {
            "task.created": "task_ref",
            "task.completed": "task_ref",
            "calendar.event.created": "event_ref",
            "email.received": "message_ref",
        }
        for index, event_type in enumerate(references):
            status, response = self.request("POST", "/v1/events", "owner-one", {
                "event_type": event_type,
                "idempotency_key": "allowed-" + str(index),
                "payload": {references[event_type]: "source-" + str(index)},
            })
            self.assertEqual(status, 202)
            self.assertEqual(response["event"]["event_type"], event_type)

    def test_clients_cannot_submit_workflow_definitions_or_ambiguous_json(self):
        body = {
            "event_type": "task.created", "idempotency_key": "task-2",
            "payload": {}, "workflow_name": "shell", "definition": [],
        }
        self.assertEqual(self.request("POST", "/v1/events", "owner-one", body)[0], 400)
        self.assertEqual(self.request(
            "POST", "/v1/events", "owner-one",
            raw=b'{"event_type":"task.created","event_type":"email.received","idempotency_key":"x","payload":{}}',
        )[0], 400)
        self.assertEqual(self.request(
            "POST", "/v1/events", "owner-one",
            raw=b'{"event_type":"task.created","idempotency_key":"x","payload":{"x":NaN}}',
        )[0], 400)

    def test_rejects_duplicate_and_out_of_range_query_parameters(self):
        self.assertEqual(self.request(
            "GET", "/v1/events", "owner-one", query=b"limit=10&limit=20",
        )[0], 400)
        self.assertEqual(self.request(
            "GET", "/v1/events", "owner-one", query=b"limit=101",
        )[0], 400)
        self.assertEqual(self.request(
            "GET", "/v1/events", "owner-one", query=b"limit",
        )[0], 400)
        self.assertEqual(self.request(
            "GET", "/v1/events", "owner-one", duplicate_auth=True,
        )[0], 401)
        self.assertEqual(self.request(
            "POST", "/v1/events", "owner-one", raw_chunks=[b""] * 65,
        )[0], 400)
        self.assertEqual(self.request(
            "GET", "/v1/events", "x" * 257,
        )[0], 401)

    def test_owner_scoped_dispatch_does_not_claim_other_owners_events(self):
        first = self.store.accept(
            owner_id="owner-one", event_type="task.created", idempotency_key="one",
            payload={"task_ref": "one"}, workflow_name="event-review",
            definition=[{"name": "review", "action": "emit", "argument": "Review event", "requires_approval": True}],
        )
        second = self.store.accept(
            owner_id="owner-two", event_type="task.created", idempotency_key="two",
            payload={"task_ref": "two"}, workflow_name="event-review",
            definition=[{"name": "review", "action": "emit", "argument": "Review event", "requires_approval": True}],
        )
        workflow_store = WorkflowRunStore(str(Path(self.tmp.name) / "tasks.sqlite"))
        result = self.store.dispatch_pending(
            workflow_store, worker_id="owner-one-dispatcher", owner_id="owner-one",
        )
        self.assertEqual([item["event_id"] for item in result], [first["event_id"]])
        self.assertEqual(self.store.get(first["event_id"], owner_id="owner-one")["state"], "dispatched")
        self.assertEqual(self.store.get(second["event_id"], owner_id="owner-two")["state"], "pending")


    def test_event_payload_accepts_only_bounded_opaque_references(self):
        valid = self.request("POST", "/v1/events", "owner-one", {
            "event_type": "email.received", "idempotency_key": "mail-ref-only",
            "payload": {"message_ref": "mail-123"},
        })
        self.assertEqual(valid[0], 202)
        for payload in (
            {"message_ref": "mail-124", "body": "private message body"},
            {"message_ref": "mail-125", "subject": "private subject"},
            {"message_ref": ""},
            {"message_ref": "x" * 257},
            {"message_ref": "bad\\x00reference"},
        ):
            with self.subTest(payload=payload):
                response = self.request("POST", "/v1/events", "owner-one", {
                    "event_type": "email.received",
                    "idempotency_key": "invalid-" + str(len(payload.get("message_ref", ""))),
                    "payload": payload,
                })
                self.assertEqual(response[0], 400)

if __name__ == "__main__":
    unittest.main()
