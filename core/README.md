# core/

The engine room, with no AI in it except the one Claude wrapper. Loading, checking, cleaning, statistics and the safety checks all live here.

| File | What it does |
|---|---|
| `database.py` | Opens DuckDB: a read-only reader for analysis, and a gated writer for cleaning |
| `ingestion.py` | Loads CSVs and profiles every column |
| `preview.py` | The raw-data preview: first 100 rows, with filters that search the whole file |
| `dq_checks.py` | The fixed data quality checks and the quality score |
| `issue_actions.py` | Your action per quality issue (exclude, flag, fill, cap, your own SQL) as checked SQL |
| `cleaning.py` | Checks, applies and reverts cleaning steps; raw tables never change |
| `export_clean.py` | The clean data download: CSVs plus a cleaning log |
| `semantic_checks.py` | Checks Claude's semantic layer against the data, incl. join match rates |
| `sql_guard.py` | Checks every SQL query before it runs |
| `provenance.py` | Matches every number to the tool result it cites, and repeats every calculation |
| `stats.py` | The statistics behind the statistical lens (no extra libraries) |
| `writing.py` | The house style check on Claude's words |
| `formatting.py`, `naming.py` | Numbers, periods and names written the way people write them |
| `glossary.py` | The one-line meanings behind the info icons |
| `llm.py` | The one place that calls Claude: structured replies, retries, cost meter, budget cap, caching |
| `logger.py` | The JSON-lines run log |
