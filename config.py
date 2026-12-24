"""
config.py: every setting for the project in one place.

Think of this as the "assumptions" tab of a spreadsheet model: other files
read their numbers from here, so changing a limit means editing one line.
Why the limits are what they are: docs/DECISIONS.md (D14, D18, D27).
"""

from pathlib import Path

# ---------------------------------------------------------------------------
# Folders and files
# ---------------------------------------------------------------------------

# The folder this file lives in, i.e. the top of the project.
PROJECT_ROOT = Path(__file__).parent

# Where the data generator writes its CSV files.
RAW_DATA_DIR = PROJECT_ROOT / "data" / "raw"

# The second demo dataset (a SaaS subscription business), written by data/generate_saas.py.
SAAS_DATA_DIR = PROJECT_ROOT / "data" / "raw_saas"

# The DuckDB database file. DuckDB keeps a whole database in one file.
DATABASE_PATH = PROJECT_ROOT / "analytics.duckdb"

# Each run of the pipeline writes its log here, in runs/<run_id>/log.jsonl
RUNS_DIR = PROJECT_ROOT / "runs"

# ---------------------------------------------------------------------------
# Safety limits
# ---------------------------------------------------------------------------

# The SQL guard adds "LIMIT 1000" to any query that has no LIMIT, so one query
# can never pull millions of rows into the app.
MAX_QUERY_ROWS = 1000

# Cleaning steps may only create tables whose names start with this prefix.
# The raw tables you uploaded are never changed.
CLEAN_TABLE_PREFIX = "clean_"

# ---------------------------------------------------------------------------
# Profiling
# ---------------------------------------------------------------------------

# How many example values to show for each column in a profile.
PROFILE_SAMPLE_VALUES = 5

# The "Preview data" pop-up: rows shown at once (filters still search the whole file), and
# the most distinct values a column may have to get a tick list instead of a search box.
PREVIEW_ROWS = 100
PREVIEW_MAX_TICKS = 50

# ---------------------------------------------------------------------------
# AI models
# ---------------------------------------------------------------------------

ANALYTICS_MODEL = "claude-haiku-5-5"   # default for the analysis plan and agent loop; Sonnet is one click away in the app
SIMPLE_MODEL = "claude-haiku-5-5"      # quick one-shot steps: semantic layer, DQ explanations, cleaning SQL

# The most text (in tokens, roughly 3/4 of a word each) Claude may write in one reply.
LLM_MAX_TOKENS = 16000

# How many times to ask again if Claude's reply doesn't fit the required shape.
LLM_FORMAT_RETRIES = 1

# Price per million tokens in US dollars, used to show an estimated cost and to
# enforce the budget cap. Check https://www.anthropic.com/pricing if these look out of date.
#   input        normal input tokens
#   output       tokens Claude writes (thinking counts as output)
#   cache_write  input tokens saved into the prompt cache (1.25 x input)
#   cache_read   input tokens read back from the cache (much cheaper than input)
PRICE_PER_MILLION_TOKENS = {
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_write": 0.125, "cache_read": 0.01},
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_read": 0.10},
}

# Folder with the prompt text files (plain Markdown, one per agent).
PROMPTS_DIR = PROJECT_ROOT / "prompts"

# ---------------------------------------------------------------------------
# Analysis tools
# ---------------------------------------------------------------------------

# Segments with fewer rows than this get a "small sample" flag, so nobody
# reads too much into a city with 12 orders.
MIN_SEGMENT_ROWS = 30

# The most rows a tool sends back (the app can show more; the AI never needs more).
TOOL_MAX_ROWS = 50

# ---------------------------------------------------------------------------
# The analytics agent and its cost controls
# ---------------------------------------------------------------------------

# Models you can pick in the app's settings for the analysis plan and the agent
# loop. The one-shot steps (semantic layer, quality, cleaning) always use SIMPLE_MODEL.
# The first one is the default. Haiku first: it is about 20x cheaper, which is
# what you want while building and testing. Switch to Sonnet for the real demo.
MODEL_CHOICES = {
    "Haiku 5.5 (about 20x cheaper)": "claude-haiku-5-5",
    "Sonnet 5.5 (better reasoning)": "claude-sonnet-5-5",
}

# Budget cap: the most one run may spend on Claude, in US dollars. At
# BUDGET_WARN_SHARE of it the agent is told to wrap up; at 100% no more calls are made.
RUN_BUDGET_USD = 1.00
BUDGET_WARN_SHARE = 0.8

# Step cap: scales with the approved plan, so a bigger plan gets a bigger allowance.
#   cap = TOOL_CALLS_PER_ITEM x (plan steps + your own instructions) + TOOL_CALLS_SPARE,
#   never below MIN_TOOL_CALLS and never above MAX_TOOL_CALLS (the hard ceiling).
# The budget cap above stays the real cost guard. When the cap is hit, the findings page
# offers a Continue button that adds CONTINUE_TOOL_CALLS more.
TOOL_CALLS_PER_ITEM = 2
TOOL_CALLS_SPARE = 3
MIN_TOOL_CALLS = 6
MAX_TOOL_CALLS = 30
CONTINUE_TOOL_CALLS = 6

# "Question this" on a finding: the most new queries Claude may run to check it.
REVIEW_MAX_QUERIES = 5

# How hard Claude thinks in the agent loop: "low", "medium" or "high".
# Thinking tokens are billed as output, so higher effort costs more.
AGENT_EFFORT = "medium"

# Truncation: the most a single tool result may show Claude. The app keeps the
# full result (and its SQL) for you and for the provenance check.
TOOL_RESULT_ROWS_FOR_AI = 20
TOOL_RESULT_CHARS_FOR_AI = 6000

# If Sonnet declines a request for safety reasons (very rare), the API can
# automatically re-run it on another model. Haiku has no such fallback.
REFUSAL_FALLBACK_MODELS = {"claude-sonnet-5-5"}
