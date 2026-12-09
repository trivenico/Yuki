import hashlib
import json

from core.task_result_context import build_task_result_context
from core.working_memory import WorkingMemory


def test_task_result_context_exposes_stable_integrity_provenance():
    result_data = {"finding": "Preserve owner isolation", "score": 0.9}
    rendered = build_task_result_context("task-42", {"research": result_data})
    assert rendered is not None
    record = json.loads(rendered.split("\\n", 1)[1])
    canonical = json.dumps(
        result_data, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )
    assert record["source"] == "task_execution_result"
    assert record["trust"] == "untrusted_reference"
    assert record["task_id"] == "task-42"
    assert record["step_id"] == "research"
    assert record["result_sha256"] == hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def test_working_memory_context_identifies_ephemeral_source_scope_and_digest():
    memory = WorkingMemory()
    memory.add(
        owner_id="owner-1", conversation_id="conversation-1",
        task_id="task-42", content="The task must preserve owner isolation.",
    )
    rendered = memory.render_context(
        owner_id="owner-1", conversation_id="conversation-1",
        task_id="task-42", query="preserve owner isolation", max_chars=2000,
    )
    assert rendered is not None
    payload = rendered.split("\\n", 1)[1]
    record = json.loads(payload)[0]
    expected = hashlib.sha256(
        "The task must preserve owner isolation.".encode("utf-8")
    ).hexdigest()
    assert record["source"] == "working_memory"
    assert record["trust"] == "untrusted_reference"
    assert record["scope"] == "task"
    assert record["entry_sha256"] == expected
    assert record["content"] == "The task must preserve owner isolation."


def test_working_memory_context_marks_conversation_scope_without_task_id():
    memory = WorkingMemory()
    memory.add(
        owner_id="owner-1", conversation_id="conversation-1",
        content="The next milestone is context integration.",
    )
    rendered = memory.render_context(
        owner_id="owner-1", conversation_id="conversation-1",
        query="context integration", max_chars=2000,
    )
    assert rendered is not None
    record = json.loads(rendered.split("\\n", 1)[1])[0]
    assert record["scope"] == "conversation"
