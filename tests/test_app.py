"""
Clicks through the whole web app in a test, with a fake Claude.

Streamlit's AppTest runs app.py without a browser and lets the test click
buttons and tick boxes like a user would. This checks every stage renders
and the checkpoints work, without spending anything on the API.
"""

import pytest
from streamlit.testing.v1 import AppTest

import config
from data.generate_ecommerce import generate
from tests.fakes import FakeLLM
from tests.test_pipeline import CLEANING, ECOMMERCE_CONTEXT


def click(at, label):
    next(b for b in at.button if b.label == label).click()
    at.run()
    assert not at.exception, at.exception


@pytest.fixture
def app(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    generate(raw)
    monkeypatch.setattr(config, "RAW_DATA_DIR", raw)
    monkeypatch.setattr(config, "RUNS_DIR", tmp_path / "runs")
    at = AppTest.from_file("../app.py", default_timeout=120)
    at.session_state["test_llm"] = FakeLLM([
        ECOMMERCE_CONTEXT,
        {"items": [{"issue_number": n, "explanation": "Explained."} for n in range(1, 40)]},
        CLEANING,
    ])
    at.run()
    return at


def test_click_through_every_stage(app):
    at = app
    assert at.title[0].value == "1. Load your data"

    click(at, "Use the demo e-commerce data")
    assert at.title[0].value == "2. What's in the data"

    click(at, "Ask Claude to propose the semantic layer")
    assert "Checkpoint 1" in at.title[0].value
    assert any("no errors" in s.value for s in at.success)

    click(at, "Approve and continue")
    assert "Checkpoint 2" in at.title[0].value
    boxes = [c for c in at.checkbox if c.label == "Approve this step"]
    assert len(boxes) == 4
    for box in boxes[:3]:   # approve three steps, leave the fourth unticked (= rejected)
        box.check()
    at.run()

    click(at, "Apply the approved steps")
    assert at.title[0].value == "5. Clean data ready"
    steps = at.session_state["state"].steps
    assert [s.status for s in steps] == ["approved", "approved", "approved", "rejected"]

    click(at, "Run tool")  # breakdown_by with example arguments
    assert not at.error

    revert = next(b for b in at.button if b.label == "Revert")
    revert.click()
    at.run()
    assert at.session_state["state"].steps[0].status == "reverted"
