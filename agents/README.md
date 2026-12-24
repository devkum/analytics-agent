# agents/

The 11 Claude agents. Each one builds its prompt from `prompts/`, calls Claude through `core/llm.py`, and returns a checked Pydantic object. Code checks every reply before anyone sees it. Most agents make one call; the analytics and review agents loop through tools.

| File | Agent | What it does |
|---|---|---|
| `semantic_agent.py` | Semantic | Proposes what each table means: keys, joins, metrics, dimensions |
| `quality_agent.py` | Quality | Explains each data quality issue in business terms and recommends an action |
| `transform_agent.py` | Cleaning | Writes the cleaning SQL, one step per fix |
| `analytics_agent.py` | Planner + Analytics | Turns the question into a plan, then runs the tool loop and hands in findings |
| `review_agent.py` | Review ("Question this") | Checks one questioned finding again and proposes a correction you accept or reject |
| `viz_agent.py` | Chart | Picks a chart for each finding |
| `report_agent.py` | Report | Writes the report's words with `{n1}` placeholders that code fills in |
| `story_agent.py` | Storyline | Orders several analyses into one combined report |
| `metric_agent.py` | Metric helper | Turns a plain-English metric into a checked definition |
| `helper_agent.py` | Ask Claude | Answers questions at each checkpoint, read-only |
