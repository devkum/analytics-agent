"""The end-to-end script, run with a fake Claude: it must finish and write report.html."""

import sys

import config
import run_demo
from data.generate_ecommerce import generate
from tests.fakes import FakeLLM, text, tool
from tests.test_pipeline import CLEANING, ECOMMERCE_CONTEXT
from tests.test_report import OCT_NOV, PLAN, submit


def test_run_demo_writes_the_report(tmp_path, monkeypatch, capsys):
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
    monkeypatch.setattr(run_demo, "LLM", lambda **kw: fake)
    monkeypatch.setattr(sys, "argv", ["run_demo.py"])
    run_demo.main()
    out = capsys.readouterr().out
    assert "PUNE DROVE THE DROP" in out and "Report:" in out
    assert list((tmp_path / "runs").glob("*/report_1.html"))
    assert list((tmp_path / "runs").glob("*/report_1.pptx"))
    assert list((tmp_path / "runs").glob("*/dashboard.html"))


def test_quality_only_needs_no_claude(tmp_path, monkeypatch, capsys):
    raw = tmp_path / "raw"
    generate(raw)
    monkeypatch.setattr(config, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(config, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(run_demo, "LLM", lambda **kw: (_ for _ in ()).throw(AssertionError("no Claude calls")))
    monkeypatch.setattr(sys, "argv", ["run_demo.py", "--data", str(raw), "--quality-only"])
    run_demo.main()
    out = capsys.readouterr().out
    assert "Quality score:" in out and "orders" in out
