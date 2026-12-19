"""
core/glossary.py: one-line meanings for the words a reviewer has to judge (Day 5).

They appear as small (?) info icons next to the term in the app, so you never
have to leave the page to remember what "additive" or "match rate" means. Each
one says what the term means and gives an example. The same text is given to
the Ask Claude box, so its answers use the same definitions as the icons.
"""

TERMS = {
    "additive": "Do the values for each segment add up to the total? Example: revenue yes (city A + city B = all "
                "cities); distinct customers no (one customer can buy in two cities); averages and ratios no.",
    "grain": "What one row of the table means. Example: 'one row per order'. Getting it wrong double counts: "
             "a table with one row per order line has several rows for one order.",
    "time_column": "The date that places each row in time, used for 'October vs November'. Example: order_date, "
                   "not delivered_at, if you want revenue by when it was ordered.",
    "match_rate": "The share of rows whose join key finds a partner in the other table, measured by code. Example: "
                  "93% means 7% of orders point at a product that isn't in the products table.",
    "expression": "The SQL calculation of a metric over its table. Example: SUM(amount) for revenue, COUNT(*) for "
                  "number of orders, AVG(amount) for average order value.",
    "filter": "A business rule: which rows count toward a metric. Example: status = 'delivered', so cancelled "
              "orders are not revenue. Leave empty to count every row.",
    "unit": "How the metric's numbers are written. Example: currency (97.4M), count (9,203), percent (-6.3%).",
    "role": "What a column is for. id: identifies a row; timestamp: a date; measure: a number you add up; "
            "dimension: something you group by (city); status: an outcome (delivered); text: free text.",
    "date_rule": "Two dates where one can't come before the other. Example: delivered_at can't be before "
                 "order_date. The quality checks count rows that break it.",
    "quality_score": "100 x (1 - weighted bad cells / all cells). High-severity issues count fully, medium half, "
                     "low a quarter. Example: 99.8 means about 2 in 1,000 cells have a problem.",
    "rows_changed": "Rows a step removes or modifies, measured by code as if the step ran alone on the raw table. "
                    "Example: 'changes 630 of 52,000 rows'.",
    "flag": "Keep every row but add a true/false column marking the affected ones. Example: dq_flag_negative_values"
            "_amount = true for refunds, so you can include or exclude them later.",
    "confidence": "How sure the finding is. Established: a tool result shows it directly. Likely: consistent with "
                  "the results, but another explanation is possible. Not established: the data can't show it.",
    "question_type": "Decides how the answer is explained. Driver: why did X change (a bridge chart and the main "
                     "driver). Comparison: a ranking. Trend: a line with its turning point. Snapshot: the biggest parts.",
    "contribution_pts": "Effect on total: a segment's change as a % of the starting total. Pune -8.7M on an 87.5M "
                        "total = -9.9%. These add up to the total % change, so they never go past 100% like 'share of change'.",
    "share_of_losses": "Of everything lost, the share each falling segment lost. Only falling segments count, so the "
                       "shares add up to 100%. Example: of the revenue lost, 95% came from Pune. Share of gains works "
                       "the same way for growing segments.",
    "step_cap": "The most tool calls the agent may make: about 2 per plan step and per instruction of yours, plus "
                "3 spare, at most 30. The budget cap is the real cost guard.",
    "placeholder": "A number in the report's words is written as {n3}; code swaps in the traced value, so the "
                   "report can't contain a number nobody computed.",
}


def term(name: str) -> str:
    """The help text for a term ('' if unknown, so a typo never breaks the page)."""
    return TERMS.get(name, "")


def as_text() -> str:
    return "\n".join(f"- {k.replace('_', ' ')}: {v}" for k, v in TERMS.items())
