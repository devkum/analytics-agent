# tests/

242 automated tests. They use a fake Claude (`fakes.py`) that replays scripted replies, so they never call the real API and cost nothing. Run them all with `pytest`.

| File | What it holds |
|---|---|
| `conftest.py` | A tiny hand-made shop where every right answer is known |
| `fakes.py` | The fake Claude |
| `saas_context.py` | A correct semantic layer for the SaaS demo |
| `test_*.py` | One file per part of the project, from the SQL guard and quality checks to a full click-through of the app (`test_app.py`) and the terminal script (`test_run_demo.py`) |
