# dashboard/

Everything visual that code draws from tool results: charts, KPI cards, readable tables and the offline dashboard. No AI here.

| File | What it does |
|---|---|
| `charts.py` | Turns Claude's chart pick (a `ChartSpec`) into a Plotly chart, incl. bridges (waterfalls) |
| `kpis.py` | The KPI cards at the top of the report and dashboard |
| `tables.py` | Findings as small, self-explaining tables, incl. "where the losses / gains came from" |
| `stats_tables.py` | Tables for the statistical-lens tools ("Is the change real?") |
| `export.py` | Builds the offline multi-tab dashboard from a pre-aggregated cube |
| `templates/dashboard.html.j2` | The dashboard's HTML template |
