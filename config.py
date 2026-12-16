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
# AI models (used from Day 2; listed now so all settings live together)
# ---------------------------------------------------------------------------

ANALYTICS_MODEL = "claude-sonnet-5-5"  # the reasoning-heavy analytics loop
SIMPLE_MODEL = "claude-haiku-5-5"      # quick one-shot steps (labels, explanations)
