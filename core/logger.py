"""
core/logger.py: the run log.

Every important event in a run (a table loaded, a check run, later every AI
call and tool call) is written as one line of JSON in runs/<run_id>/log.jsonl.

Why one JSON object per line ("JSON Lines")?
- If the program crashes halfway, every line written so far is still readable.
- You can open it in any text editor.
- pandas can load it back into a table with one call: pd.read_json(path, lines=True)

Analogy: this is the audit trail of a spreadsheet, a timestamped list of
"who changed what", kept automatically.
"""

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

import config


class RunLogger:
    """Writes events for one run into runs/<run_id>/log.jsonl."""

    def __init__(self, run_id: str | None = None, runs_dir: Path | None = None):
        # A run id is a short unique label such as "20261216-194500-a1b2c3".
        # It starts with the date and time, so runs sort in order.
        if run_id is None:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            run_id = f"{stamp}-{uuid.uuid4().hex[:6]}"
        self.run_id = run_id

        folder = Path(runs_dir or config.RUNS_DIR) / run_id
        folder.mkdir(parents=True, exist_ok=True)
        self.path = folder / "log.jsonl"

    def log(self, event: str, **details) -> None:
        """Append one event. Example: logger.log("table_loaded", table="orders", rows=50000)"""
        record = {
            "time": datetime.now(timezone.utc).isoformat(),
            "run_id": self.run_id,
            "event": event,
            **details,
        }
        # "a" means append: add to the end of the file, never overwrite it.
        # default=str turns things JSON cannot store (like dates) into text.
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, default=str) + "\n")
