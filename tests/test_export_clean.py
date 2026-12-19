"""Day 6: the clean data download, a ZIP of CSVs plus a cleaning log. Uses the demo data and FakeLLM."""

import csv
import io
import zipfile

from core.export_clean import clean_data_zip
from tests.test_pipeline import state  # noqa: F401  (the shared, cleaned demo run)


def test_zip_holds_every_clean_table_and_the_log(state):
    z = zipfile.ZipFile(io.BytesIO(clean_data_zip(state)))
    names = set(z.namelist())
    assert {f"clean_{t}.csv" for t in state.clean_summary} <= names
    assert {"cleaning_log.csv", "CLEANING_LOG.md"} <= names
    orders = list(csv.DictReader(io.StringIO(z.read("clean_orders.csv").decode())))
    assert len(orders) == state.clean_summary["orders"]["clean_rows"]
    log = list(csv.DictReader(io.StringIO(z.read("cleaning_log.csv").decode())))
    assert [r["step"] for r in log] == [s.step_id for s in state.steps]
    dedupe = log[0]
    assert dedupe["proposed_by"] == "Claude" and dedupe["applied"] == "yes" and int(dedupe["rows_dropped"]) > 0
    filled = next(r for r in log if r["title"] == "Label missing cities")
    assert int(filled["rows_filled_or_changed"]) > 0 and filled["rows_dropped"] == "0"
    md = z.read("CLEANING_LOG.md").decode()
    assert "Quality score" in md and "SELECT DISTINCT * FROM {input}" in md


def test_step_effect_counts():
    from core.export_clean import step_effect
    from schemas.quality import CleaningStep
    s = CleaningStep(step_id="u1", table="t", title="x", why="", sql="", original_sql="",
                     rows_before=100, rows_after=100, rows_changed=7)
    assert step_effect(s, flag_added=True) == {"rows_dropped": 0, "rows_flagged": 7, "rows_filled_or_changed": 0}
    s.rows_after, s.rows_changed = 95, 9
    assert step_effect(s, flag_added=False) == {"rows_dropped": 5, "rows_flagged": 0, "rows_filled_or_changed": 4}
