"""Tests for the read-only Ask Claude box and the glossary behind the info icons (Day 5)."""

from agents.helper_agent import ask_about_page
from core.glossary import TERMS, term
from tests.fakes import FakeLLM


def test_answer_comes_from_the_page_and_the_glossary():
    llm = FakeLLM(answers=[{"answer": "No: a customer can buy in two cities."}])
    answer = ask_about_page("Is distinct customers additive?", "Checkpoint 1", "Metrics: customers = COUNT(DISTINCT ...)", llm)
    assert answer == "No: a customer can buy in two cities."
    prompt = llm.prompts[0]
    assert "COUNT(DISTINCT" in prompt and "Glossary" in prompt and TERMS["additive"] in prompt
    assert llm.stages == ["ask_claude"]                     # metered under its own name in the cost meter


def test_every_reviewer_term_has_a_meaning_and_an_example():
    for name in ("additive", "grain", "match_rate", "filter", "confidence"):
        assert "Example" in term(name) or "Established" in term(name)
    assert term("no_such_term") == ""
