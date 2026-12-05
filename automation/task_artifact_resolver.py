"""Owner- and task-scoped resolver for journaled specialist evidence artifacts.

The task journal authorizes which references a task declared. A separate trusted
byte loader supplies the content; this adapter never interprets references as
paths or URLs and never exposes artifact bytes to task-event consumers.
"""
from __future__ import annotations

import re
from typing import Callable

from automation.task_runtime import TaskRuntime

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")
_MAX_ARTIFACTS = 1000
_PAGE_SIZE = 100
_MAX_BYTES = 2 * 1024 * 1024


class TaskArtifactEvidenceResolver:
    """Resolve only references journaled by one authorized owner/task pair.

    load_bytes is a trusted storage adapter. It receives the authenticated
    owner, task ID, and opaque artifact reference; it must not interpret the
    reference as an arbitrary filesystem path or URL.
    """

    def __init__(
        self,
        runtime: TaskRuntime,
        *,
        actor_id: str,
        task_id: str,
        load_bytes: Callable[[str, str, str], bytes],
    ) -> None:
        if not isinstance(runtime, TaskRuntime):
            raise TypeError("runtime must be a TaskRuntime")
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200 or chr(0) in actor_id:
            raise ValueError("actor_id must be bounded non-empty text")
        if not isinstance(task_id, str) or not _ID.fullmatch(task_id):
            raise ValueError("task_id must be a bounded identifier")
        if not callable(load_bytes):
            raise TypeError("trusted load_bytes callback required")
        self.runtime = runtime
        self.actor_id = actor_id
        self.task_id = task_id
        self.load_bytes = load_bytes

    def _journaled_references(self) -> set[str]:
        references: set[str] = set()
        cursor = 0
        for page_number in range((_MAX_ARTIFACTS // _PAGE_SIZE) + 1):
            events = self.runtime.events(
                actor_id=self.actor_id,
                task_id=self.task_id,
                after_sequence=cursor,
                limit=_PAGE_SIZE,
            )
            if not events:
                return references
            if page_number == _MAX_ARTIFACTS // _PAGE_SIZE:
                raise ValueError("task artifact event history exceeds the resolver scan limit")
            for event in events:
                if event.task_id != self.task_id:
                    raise PermissionError("task event scope mismatch")
                cursor = max(cursor, event.sequence)
                if event.kind != "task.artifact" or not isinstance(event.payload, dict):
                    continue
                reference = event.payload.get("reference")
                artifact_type = event.payload.get("artifact_type")
                if (
                    isinstance(reference, str) and _ID.fullmatch(reference)
                    and isinstance(artifact_type, str) and _ID.fullmatch(artifact_type)
                ):
                    references.add(reference)
            if len(events) < _PAGE_SIZE:
                return references
        raise ValueError("task artifact event history exceeds the resolver scan limit")

    def __call__(self, reference: str) -> bytes:
        if not isinstance(reference, str) or not _ID.fullmatch(reference):
            raise ValueError("evidence reference must be a bounded opaque identifier")
        if reference not in self._journaled_references():
            raise KeyError("evidence reference was not journaled by this task")
        content = self.load_bytes(self.actor_id, self.task_id, reference)
        if not isinstance(content, bytes) or len(content) > _MAX_BYTES:
            raise ValueError("resolved evidence must be bytes within the 2 MiB limit")
        return content
