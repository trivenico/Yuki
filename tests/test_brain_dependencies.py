import unittest

from core.brain_dependencies import build_brain_dependency_audit


class BrainDependencyAuditTests(unittest.TestCase):
    def test_missing_composed_dependencies_are_reported(self):
        report = build_brain_dependency_audit(object(), None, None)
        statuses = {item['key']: item['status'] for item in report['checks']}
        self.assertEqual(report['status'], 'degraded')
        self.assertEqual(statuses['executive_planner'], 'disconnected')
        self.assertEqual(statuses['knowledge_memory'], 'disconnected')
        self.assertEqual(statuses['recovery_approval_gate'], 'disconnected')
        self.assertEqual(report['tool_execution'], 'deny_all')
        self.assertEqual(report['side_effects'], 'none')

    def test_planner_knowledge_and_recovery_identity_edges(self):
        planner = object()
        executive = type('Executive', (), {'planner': planner})()
        memory = object()
        indexer = type('Indexer', (), {'memory': memory})()
        gate = type('Gate', (), {'_approve': lambda self, proposal: True,
            'propose': lambda self, *args: None,
            'execute_approved': lambda self, *args: None})()
        audit = type('Audit', (), {'record': lambda self, *args: None,
            'recent': lambda self, *args: []})()
        report = build_brain_dependency_audit(
            object(), None, None, executive_planner=executive, planner=planner,
            knowledge_indexer=indexer, searchable_memory=memory,
            recovery_engine=gate, recovery_audit=audit)
        statuses = {item['key']: item['status'] for item in report['checks']}
        self.assertEqual(statuses['executive_planner'], 'connected')
        self.assertEqual(statuses['knowledge_memory'], 'connected')
        self.assertEqual(statuses['recovery_approval_gate'], 'connected')
        self.assertEqual(statuses['recovery_audit_sink'], 'connected')


if __name__ == '__main__':
    unittest.main()
