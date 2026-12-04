def test_owner_cannot_append_contradictory_approval_after_rejection(tmp_path):
    owner, _, _, journal = _setup(tmp_path)
    decision = journal.propose(
        owner=owner, actor_id="service", plan_id="plan-1",
        subtask_id="subtask-1",
    )
    base = dict(
        owner=owner, actor_id="owner-a", session_id="session",
        plan_id="plan-1", decision_id=decision.decision_id,
    )
    journal.record_owner_decision(**base, approved=False)
    with pytest.raises(TenantRecoveryJournalError, match="already"):
        journal.record_owner_decision(**base, approved=True)
    events = journal.list_events(
        owner=owner, actor_id="service", plan_id="plan-1",
        decision_id=decision.decision_id,
    )
    assert [event.event_type for event in events] == ["owner_rejected"]
