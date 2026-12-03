import tempfile
import unittest
from pathlib import Path
from automation.agent_evaluation_evidence import AgentEvaluationEvidenceStore
from automation.agent_plan_evaluator import SubtaskEvaluation

class AgentEvaluationEvidenceStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/"evidence.sqlite3"
        self.store=AgentEvaluationEvidenceStore(
            self.path, authorize=lambda owner,action,plan: owner=="alice" and action in {"agent:evidence:write","agent:evidence:read"},
        )
        self.item=SubtaskEvaluation(
            "research","task-1",3,"verified","source-check","a"*64,
            "Two primary sources independently confirmed.",("source:1","source:2"),
        )
    def test_append_is_idempotent_and_survives_restart(self):
        first=self.store.append(owner_id="alice",plan_id="plan-1",evaluation=self.item)
        second=self.store.append(owner_id="alice",plan_id="plan-1",evaluation=self.item)
        self.assertEqual(first.receipt_id,second.receipt_id)
        self.assertEqual(first.receipt_digest,second.receipt_digest)
        restarted=AgentEvaluationEvidenceStore(
            self.path,authorize=lambda owner,action,plan: owner=="alice" and action=="agent:evidence:read",
        )
        records=restarted.list_plan(owner_id="alice",plan_id="plan-1")
        self.assertEqual(len(records),1)
        self.assertEqual(records[0],first)
    def test_conflicting_decision_for_same_task_version_is_rejected(self):
        self.store.append(owner_id="alice",plan_id="plan-1",evaluation=self.item)
        changed=SubtaskEvaluation(
            "research","task-1",3,"rejected","source-check","a"*64,
            "Evidence did not meet criteria.",(),
        )
        with self.assertRaisesRegex(ValueError,"conflicts"):
            self.store.append(owner_id="alice",plan_id="plan-1",evaluation=changed)
    def test_owner_authorization_is_required(self):
        with self.assertRaises(PermissionError):
            self.store.append(owner_id="mallory",plan_id="plan-1",evaluation=self.item)
        with self.assertRaises(PermissionError):
            self.store.list_plan(owner_id="mallory",plan_id="plan-1")
    def test_invalid_verified_receipt_is_rejected(self):
        invalid=SubtaskEvaluation("research","task-1",3,"verified","source-check","",
                                  "No digest.",())
        with self.assertRaisesRegex(ValueError,"requires result digest"):
            self.store.append(owner_id="alice",plan_id="plan-1",evaluation=invalid)
    def test_replan_round_reservation_is_bounded_and_idempotent(self):
        digest = "b" * 64
        self.assertTrue(self.store.reserve_replan_round(
            owner_id="alice", plan_id="plan-1", round_number=1,
            request_digest=digest, max_rounds=2,
        ))
        self.assertTrue(self.store.reserve_replan_round(
            owner_id="alice", plan_id="plan-1", round_number=1,
            request_digest=digest, max_rounds=2,
        ))
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.store.reserve_replan_round(
                owner_id="alice", plan_id="plan-1", round_number=1,
                request_digest="c" * 64, max_rounds=2,
            )
        with self.assertRaisesRegex(ValueError, "sequence"):
            self.store.reserve_replan_round(
                owner_id="alice", plan_id="plan-1", round_number=3,
                request_digest="d" * 64, max_rounds=3,
            )

    def test_null_bytes_are_rejected(self):
        with self.assertRaises(ValueError):
            self.store.list_plan(owner_id="alice" + chr(0),plan_id="plan-1")

if __name__=="__main__": unittest.main()
