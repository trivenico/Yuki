# Root-cause intelligence

Yuki can produce advisory root-cause candidates from the current health report and an
explicit dependency graph supplied by trusted application configuration.

## Configuration

Pass `dependency_graph` to `OperationalIntelligence`. Each key is a dependency
identifier and each value is the health-check names that depend on it.

```python
coordinator = OperationalIntelligence(
    monitor,
    recovery_engine,
    recovery_rules,
    dependency_graph={
        "database": ["api", "worker"],
        "message_bus": ["worker", "scheduler"],
    },
)
```

The graph is deliberately explicit. Yuki does not guess dependencies from names,
logs, exception messages, or user data.

## Evidence levels

- **High:** the dependency has a registered failing health check and at least two
  declared dependents are failing in the same health report.
- **Medium:** at least two declared dependents are failing, but the dependency itself
  is not monitored.
- **Low:** at least two declared dependents are failing while the dependency's own
  check reports healthy. This is a weak correlation and should prompt graph/check review.

Candidates include the affected check names and a plain-language explanation. A
single dependent failure is not enough to produce a candidate.

## Safety and limitations

This is correlation, not causal proof. A shared dependency may be coincidental, and
multiple upstream components may fail together. Confidence labels describe the
strength of the configured health evidence, not calibrated probabilities.

The analyzer is read-only. It does not execute recovery, alter dependency
configuration, or bypass the existing approval and verification gates. Recovery
recommendations remain separate from root-cause candidates.
