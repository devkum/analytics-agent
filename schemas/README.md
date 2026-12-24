# schemas/

Pydantic models: the agreed shape of everything passed between steps. If an agent's reply doesn't fit its model, it is sent back, so loose or malformed text never reaches the next step.

| File | What it defines |
|---|---|
| `context.py` | Table profiles and the semantic layer (tables, joins, metrics, dimensions) |
| `quality.py` | Data quality issues, the report and score, and cleaning steps |
| `analysis.py` | The analysis plan, statistical checks, findings and confidence levels |
| `review.py` | The verdict on a questioned finding, and its correction |
| `report.py` | Chart picks and the report draft |
| `story.py` | The storyline of a combined report |
