"""The end-to-end script, run with a fake Claude: it must finish and write report.html."""

import sys

import config
import run_day4
from data.generate_ecommerce import generate
from tests.fakes import FakeLLM, text, tool
from tests.test_pipeline import CLEANING, ECOMMERCE_CONTEXT
from tests.test_report import OCT_NOV, PLAN, submit


def test_run_day4_writes_the_report(tmp_path, monkeypatch, capsys):
    raw = tmp_path / "raw"
    generate(raw)
    monkeypatch.setattr(config, "RAW_DATA_DIR", raw)
    monkeypatch.setattr(config, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(config, "PROJECT_ROOT", tmp_path)
    fake = FakeLLM([
        ECOMMERCE_CONTEXT, {"items": [{"issue_number": n, "explanation": "Explained."} for n in range(1, 40)]},
        CLEANING, PLAN, {"charts": []},
        {"title": "Pune drove the drop", "executive_summary": "Revenue changed by {n1}.", "recommendations": ["Ask why."]},
    ], turns=[[text("Go."), tool("compare_periods", {"metric": "revenue", **OCT_NOV}),
               tool("breakdown_by", {"metric": "revenue", "dimension": "city", **OCT_NOV})], submit])
    monkeypatch.setattr(run_day4, "LLM", lambda **kw: fake)
    monkeypatch.setattr(sys, "argv", ["run_day4.py"])
    run_day4.main()
    out = capsys.readouterr().out
    assert "PUNE DROVE THE DROP" in out and "Report:" in out
    assert list((tmp_path / "runs").glob("*/report_1.html"))
    assert list((tmp_path / "runs").glob("*/report_1.pptx"))      # Day 5: the PowerPoint version
    assert list((tmp_path / "runs").glob("*/dashboard.html"))   # Day 5: the dashboard
