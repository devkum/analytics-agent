# tools/

The 19 analysis tools the agent can call. Each tool takes names (a metric, a dimension, a period), builds its own SQL from the approved semantic layer, runs it read-only through the SQL guard, and returns a result Claude can cite.

| File | What it holds |
|---|---|
| `generic.py` | describe_table, compare_periods, breakdown_by, decompose_metric, trend, distribution, top_n, run_sql |
| `stats_tools.py` | The statistical lens (check_change, outlier_effect, mix_vs_rate, expected_range, calendar_check, unusual_points, pareto, correlation) and product analytics (active_users, retention_cohort, funnel) |
| `registry.py` | The list of tools Claude sees, and how results are trimmed before they reach it |
| `base.py` | Shared helpers: periods, filters, joins |
