"""
Tests for the dashboard export (Day 5). No AI involved.

The tiny data: delivered revenue Oct 1000 (Pune 300, Delhi 700), Nov 1500
(Pune 100, Delhi 1400); average order value Oct 250, Nov 300.
"""

import json
from types import SimpleNamespace

from dashboard.export import build_cube, build_dashboard, metric_kind
from schemas.context import DatasetContext
from tests.conftest import context_dict


def add_up(cube, metric, month=None, **filters):
    """What the page does in JavaScript, in Python: filter the cube's rows and add them up."""
    nd = len(cube["dimensions"])
    rows = [r for r in cube["rows"] if month is None or cube["months"][r[0]] == month]
    for name, value in filters.items():
        d = next(i for i, x in enumerate(cube["dimensions"]) if x["name"].endswith(name))
        rows = [r for r in rows if cube["dimensions"][d]["values"][r[1 + d]] == value]
    col = lambda key: 1 + nd + cube["measures"].index(key)
    if metric_kind_of(cube, metric) == "sum":
        return sum(r[col(metric)] for r in rows)
    return sum(r[col(metric + "__sum")] for r in rows) / sum(r[col(metric + "__n")] for r in rows)


def metric_kind_of(cube, name):
    return next(m["kind"] for m in cube["metrics"] if m["name"] == name)


def test_cube_adds_up_to_the_real_totals(tiny_db, tiny_context):
    cube = build_cube(tiny_context, tiny_db)
    assert cube["months"] == ["2026-10", "2026-11"]
    assert [d["name"] for d in cube["dimensions"]] == ["orders.city", "products.category", "orders.status"]
    assert add_up(cube, "revenue", "2026-10") == 1000 and add_up(cube, "revenue", "2026-11") == 1500
    assert add_up(cube, "revenue", "2026-11", city="Delhi") == 1400            # a filter
    assert add_up(cube, "avg_order_value", "2026-10") == 250                   # rebuilt exactly from sum / count
    assert add_up(cube, "avg_order_value", "2026-11", city="Pune") == 100


def test_metrics_that_cant_be_added_are_never_filtered(tiny_db):
    d = context_dict()
    d["metrics"].append({"name": "customers", "description": "Distinct products sold", "table": "orders",
                         "expression": "COUNT(DISTINCT product_id)", "filter": None, "unit": "count", "additive": False})
    cube = build_cube(DatasetContext.model_validate(d), tiny_db)
    assert metric_kind_of(cube, "customers") == "fixed"
    assert cube["fixed"]["customers"] == {"2026-10": 2, "2026-11": 2}
    assert "customers" not in cube["measures"]
    assert metric_kind(DatasetContext.model_validate(d).metrics[0]) == "sum"


def test_dashboard_file_is_self_contained(tiny_db, tiny_context, tmp_path):
    state = SimpleNamespace(context=tiny_context, db_path=tiny_db, run_id="test", logger=None)
    html = build_dashboard(state, tmp_path / "dashboard.html").read_text(encoding="utf-8")
    data = json.loads(html.split("const DATA = ")[1].split(";\n")[0])
    assert data["pages"][0]["months"] == ["2026-10", "2026-11"] and data["pages"][0]["title"] == "Orders"
    assert data["quality"] is None          # no data quality report in this bare state
    assert "Plotly" in html and "<select" in html and "No AI was" in html


def test_dashboard_has_a_tab_per_subject_area_and_a_quality_tab(tmp_path):
    """Day 6: the SaaS demo has three tables with metrics over time, so three tabs, plus Overview and Data quality."""
    from data.generate_saas import generate
    from core import ingestion
    from tests.saas_context import SAAS_CONTEXT
    raw, db = tmp_path / "raw", tmp_path / "saas.duckdb"
    generate(raw)
    ingestion.load_csvs(raw, db_path=db)
    ctx = DatasetContext.model_validate(SAAS_CONTEXT)
    quality = SimpleNamespace(quality_score=99.0, issues=[])
    state = SimpleNamespace(context=ctx, db_path=db, run_id="t", logger=None, dq_report=quality, after_report=quality,
                            steps=[], issue_actions={})
    html = build_dashboard(state, tmp_path / "d.html").read_text(encoding="utf-8")
    data = json.loads(html.split("const DATA = ")[1].split(";\n")[0])
    assert [p["title"] for p in data["pages"]] == ["Subscriptions", "Product usage", "Support tickets"]
    assert data["quality"]["before"] == 99.0 and "__rows" in data["pages"][0]["measures"]
    mrr = next(m for m in data["pages"][0]["metrics"] if m["name"] == "mrr")
    assert mrr["label"] == "MRR"
