"""
config.py: every setting for the project in one place.

Think of this as the "assumptions" tab of a spreadsheet model: other files
read their numbers from here, so changing a limit means editing one line.
"""

from pathlib import Path

# ---------------------------------------------------------------------------
# Folders and files
# ---------------------------------------------------------------------------

# The folder this file lives in, i.e. the top of the project.
PROJECT_ROOT = Path(__file__).parent

# Where the data generator writes its CSV files.
RAW_DATA_DIR = PROJECT_ROOT / "data" / "raw"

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

# ---------------------------------------------------------------------------
# AI models
# ---------------------------------------------------------------------------

ANALYTICS_MODEL = "claude-sonnet-5-5"  # the reasoning-heavy analytics loop (Day 3)
SIMPLE_MODEL = "claude-haiku-5-5"      # quick one-shot steps: semantic layer, DQ explanations, cleaning SQL

# The most text (in tokens, roughly 3/4 of a word each) Claude may write in one reply.
LLM_MAX_TOKENS = 16000

# How many times to ask again if Claude's reply doesn't fit the required shape.
LLM_FORMAT_RETRIES = 1

# Price per million tokens in US dollars, used only to show an estimated cost.
# Check https://www.anthropic.com/pricing if these look out of date.
PRICE_PER_MILLION_TOKENS = {
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50},
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00},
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
