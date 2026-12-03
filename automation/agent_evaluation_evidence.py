"""Append-only owner-scoped receipts for delegated-task verification."""
from __future__ import annotations
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib, json, re, sqlite3
from pathlib import Path
from typing import Callable
from core.sqlite_file_security import prepare_private_sqlite_path
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from automation.agent_plan_evaluator import SubtaskEvaluation

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
@dataclass(frozen=True, slots=True)
class VerificationReceipt:
    owner_id: str
    plan_id: str
    subtask_id: str
    task_id: str
    task_version: int
    outcome: str
    verifier_id: str
    result_digest: str
    reason: str
    evidence: tuple[str, ...]
    receipt_id: str
    receipt_digest: str
    created_at: str

class AgentEvaluationEvidenceStore:
    """Immutable, idempotent receipt journal; never grants execution authority."""
    def __init__(self, database_path: str | Path, *, authorize: Callable[[str,str,str],bool], max_receipts_per_owner: int = 100_000):
        if not callable(authorize): raise TypeError("trusted authorization callback required")
        if type(max_receipts_per_owner) is not int or not 1 <= max_receipts_per_owner <= 1_000_000: raise ValueError("invalid receipt capacity")
        self.database_path = prepare_private_sqlite_path(database_path)
        self.authorize, self.max_receipts_per_owner = authorize, max_receipts_per_owner
        with closing(self._connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS agent_verification_receipts(
                owner_id TEXT NOT NULL, plan_id TEXT NOT NULL, subtask_id TEXT NOT NULL,
                task_id TEXT NOT NULL, task_version INTEGER NOT NULL, outcome TEXT NOT NULL,
                verifier_id TEXT NOT NULL, result_digest TEXT NOT NULL, reason TEXT NOT NULL,
                evidence_json TEXT NOT NULL, receipt_id TEXT NOT NULL, receipt_digest TEXT NOT NULL,
                created_at TEXT NOT NULL, PRIMARY KEY(owner_id,receipt_id),
                UNIQUE(owner_id,plan_id,subtask_id,task_id,task_version,verifier_id))""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_agent_receipts_plan ON agent_verification_receipts(owner_id,plan_id,created_at)")
            db.execute("""CREATE TABLE IF NOT EXISTS agent_replan_rounds (
                owner_id TEXT NOT NULL, plan_id TEXT NOT NULL, round_number INTEGER NOT NULL,
                request_digest TEXT NOT NULL, created_at TEXT NOT NULL,
                PRIMARY KEY(owner_id,plan_id,round_number))""")
    def _connect(self):
        self.database_path = prepare_private_sqlite_path(self.database_path)
        db = sqlite3.connect(self.database_path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000"); db.execute("PRAGMA synchronous=FULL"); db.execute("PRAGMA foreign_keys=ON")
        return db
    @staticmethod
    def _text(value, field, limit=200):
        if not isinstance(value,str) or not value.strip() or len(value)>limit or "\x00" in value: raise ValueError(f"{field} must be bounded non-empty text")
        return value.strip()
    def _allowed(self, owner, action, plan):
        try: return self.authorize(owner,action,plan) is True
        except Exception: return False
    @staticmethod
    def _canonical(payload):
        return json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)
    @classmethod
    def _digest(cls,payload): return hashlib.sha256(cls._canonical(payload).encode()).hexdigest()
    def append(self, *, owner_id: str, plan_id: str, evaluation: SubtaskEvaluation) -> VerificationReceipt:
        owner=self._text(owner_id,"owner_id"); plan=self._text(plan_id,"plan_id",128)
        if not self._allowed(owner,"agent:evidence:write",plan): raise PermissionError("verification evidence write denied")
        required = ("subtask_id","task_id","task_version","outcome","verifier_id","result_digest","reason","evidence")
        if any(not hasattr(evaluation, name) for name in required): raise TypeError("evaluation does not satisfy the verification receipt contract")
        sub=self._text(evaluation.subtask_id,"subtask_id",128); task=self._text(evaluation.task_id,"task_id",128)
        verifier=self._text(evaluation.verifier_id,"verifier_id",128); reason=self._text(evaluation.reason,"reason",1000)
        if type(evaluation.task_version) is not int or evaluation.task_version<0: raise ValueError("invalid task version")
        if evaluation.outcome not in {"verified","rejected","pending"}: raise ValueError("invalid outcome")
        result_digest=evaluation.result_digest
        if not isinstance(result_digest,str) or (result_digest and not re.fullmatch(r"[a-f0-9]{64}",result_digest)): raise ValueError("invalid result digest")
        if evaluation.outcome=="verified" and not result_digest: raise ValueError("verified receipt requires result digest")
        if not isinstance(evaluation.evidence,tuple) or len(evaluation.evidence)>64 or any(not isinstance(x,str) or not x.strip() or len(x)>500 for x in evaluation.evidence): raise ValueError("invalid evidence references")
        evidence=tuple(x.strip() for x in evaluation.evidence)
        payload={"owner_id":owner,"plan_id":plan,"subtask_id":sub,"task_id":task,"task_version":evaluation.task_version,"outcome":evaluation.outcome,"verifier_id":verifier,"result_digest":result_digest,"reason":reason,"evidence":list(evidence)}
        digest=self._digest(payload)
        identity=[owner,plan,sub,task,evaluation.task_version,verifier]
        rid=self._digest({"receipt_identity":identity})
        created=datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old=db.execute("SELECT * FROM agent_verification_receipts WHERE owner_id=? AND receipt_id=?",(owner,rid)).fetchone()
            if old:
                receipt=self._receipt(old)
                if receipt.receipt_digest!=digest: raise ValueError("receipt key conflicts with different evidence")
                return receipt
            count=db.execute("SELECT COUNT(*) n FROM agent_verification_receipts WHERE owner_id=?",(owner,)).fetchone()["n"]
            if count>=self.max_receipts_per_owner: raise ValueError("receipt capacity reached")
            db.execute("INSERT INTO agent_verification_receipts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (owner,plan,sub,task,evaluation.task_version,evaluation.outcome,verifier,result_digest,reason,json.dumps(evidence,ensure_ascii=False),rid,digest,created))
            row=db.execute("SELECT * FROM agent_verification_receipts WHERE owner_id=? AND receipt_id=?",(owner,rid)).fetchone()
        return self._receipt(row)
    @classmethod
    def _receipt(cls,row):
        evidence=tuple(json.loads(row["evidence_json"]))
        payload={"owner_id":row["owner_id"],"plan_id":row["plan_id"],"subtask_id":row["subtask_id"],"task_id":row["task_id"],"task_version":row["task_version"],"outcome":row["outcome"],"verifier_id":row["verifier_id"],"result_digest":row["result_digest"],"reason":row["reason"],"evidence":list(evidence)}
        digest=cls._digest(payload)
        if digest!=row["receipt_digest"]: raise RuntimeError("verification receipt integrity failure")
        return VerificationReceipt(row["owner_id"],row["plan_id"],row["subtask_id"],row["task_id"],row["task_version"],row["outcome"],row["verifier_id"],row["result_digest"],row["reason"],evidence,row["receipt_id"],digest,row["created_at"])

    def reserve_replan_round(self, *, owner_id: str, plan_id: str, round_number: int,
                             request_digest: str, max_rounds: int) -> bool:
        """Durably reserve a bounded replan round; identical retries are idempotent."""
        owner=self._text(owner_id,"owner_id"); plan=self._text(plan_id,"plan_id",128)
        if not self._allowed(owner,"agent:evidence:write",plan):
            raise PermissionError("replan reservation denied")
        if type(round_number) is not int or not 1 <= round_number <= max_rounds <= 20:
            raise ValueError("replan round exceeds the configured limit")
        if not isinstance(request_digest,str) or not re.fullmatch(r"[a-f0-9]{64}",request_digest):
            raise ValueError("request_digest must be a SHA-256 digest")
        now=datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing=db.execute("SELECT request_digest FROM agent_replan_rounds WHERE owner_id=? AND plan_id=? AND round_number=?",
                                (owner,plan,round_number)).fetchone()
            if existing:
                if existing["request_digest"] != request_digest:
                    raise ValueError("replan round conflicts with a different request")
                return True
            count=db.execute("SELECT COUNT(*) n FROM agent_replan_rounds WHERE owner_id=? AND plan_id=?",
                             (owner,plan)).fetchone()["n"]
            if count >= max_rounds or round_number != count + 1:
                raise ValueError("replan round limit or sequence exceeded")
            db.execute("INSERT INTO agent_replan_rounds VALUES(?,?,?,?,?)",
                       (owner,plan,round_number,request_digest,now))
        return True

    def list_plan(self, *, owner_id: str, plan_id: str) -> tuple[VerificationReceipt,...]:
        owner=self._text(owner_id,"owner_id"); plan=self._text(plan_id,"plan_id",128)
        if not self._allowed(owner,"agent:evidence:read",plan): raise PermissionError("verification evidence read denied")
        with closing(self._connect()) as db, db:
            rows=db.execute("SELECT * FROM agent_verification_receipts WHERE owner_id=? AND plan_id=? ORDER BY created_at,receipt_id",(owner,plan)).fetchall()
        return tuple(self._receipt(row) for row in rows)
