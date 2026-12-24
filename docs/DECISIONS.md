# Decisions

One short entry per design decision: what was chosen, what else was considered,
and why. Entries are grouped by theme; the numbers (D1 to D49) are the order the
decisions were made, and code comments refer to them.

## Contents

- [Foundations](#foundations): D1, D2, D3, D13, D9
- [Trust: no invented numbers, no unsafe SQL](#trust-no-invented-numbers-no-unsafe-sql): D4, D5, D12, D15, D47, D48, D20
- [The semantic layer and the AI's role](#the-semantic-layer-and-the-ais-role): D10, D29
- [Data quality and cleaning](#data-quality-and-cleaning): D6, D7, D49, D8, D11, D28, D36
- [The analytics agent](#the-analytics-agent): D14, D27, D32
- [How the analysis thinks](#how-the-analysis-thinks): D31, D38, D34, D23, D46
- [Writing and tables people can read](#writing-and-tables-people-can-read): D33, D39, D40, D24
- [Human review](#human-review): D22, D30, D41, D43, D37
- [Outputs: report, deck, dashboard](#outputs-report-deck-dashboard): D19, D21, D25, D26, D42, D35, D44, D45
- [Cost controls](#cost-controls): D16, D17, D18

---

## Foundations

### D1. Plain Python, no agent framework
- **Chose:** our own small modules and our own agent loop.
- **Considered:** LangChain, CrewAI, LangGraph, AutoGen.
- **Why:** when something breaks we debug our own 40 lines, not a framework.
  "I wrote the loop and the guardrails myself" is easier to explain and defend.

### D2. DuckDB as the database
- **Chose:** DuckDB, a database that lives in one file inside the project.
- **Considered:** SQLite (built for app records, slower for analytics), pandas only
  (no SQL to show, harder to guard), Postgres (needs a server).
- **Why:** fast GROUP BYs on millions of rows, reads CSVs directly, needs no
  server, and supports **read-only connections**, which is a safety layer.

### D3. Synthetic data with a planted cause
- **Chose:** a generator script (`data/generate_ecommerce.py`) with a fixed seed.
- **Considered:** a public Kaggle dataset.
- **Why:** we know the true answer (Pune Electronics volume fell, linked to slow
  delivery partner DP03), so we can *prove* the agent finds the real cause
  rather than a plausible story. `tests/test_generator.py` checks the story is
  still in the data.

### D13. Each run gets its own database file
- **Chose:** `runs/<run_id>/analytics.duckdb` next to that run's log.
- **Why:** uploading a new dataset can't mix with tables from an earlier one, and a
  run's data and log stay together for debugging.

### D9. One wrapper for every Claude call, with structured output
- **Chose:** `core/llm.py` is the only file that talks to Claude. It asks for a reply
  in a Pydantic shape (the API's structured output), retries once with the error if
  the reply doesn't fit, and logs tokens, cost and time for every call.
- **Considered:** calling the API directly inside each agent; asking for JSON in the
  prompt and parsing it ourselves.
- **Why:** retries, logging and error messages are written once. Structured output
  means the reply's shape is enforced by the API, and Pydantic checks it again.


## Trust: no invented numbers, no unsafe SQL

### D4. The SQL guard parses SQL instead of searching for words
- **Chose:** sqlglot turns the SQL into a tree; we inspect the tree.
- **Considered:** a list of banned words ("DROP", "DELETE").
- **Why:** word lists both over-block (a column called `dropoff_city`) and
  under-block (comments, odd spacing, functions like `read_csv`). The tree knows
  exactly which part is a statement, a table, a column, or a function.

### D5. Two ways into the database: read-only reader and gated writer
- **Chose:** all analysis uses a read-only connection. The only writer after
  loading is `write_clean_table`, which can only create `clean_*` tables from a
  guarded SELECT.
- **Why:** defence in depth. If the guard ever misses something, the database
  itself still refuses to change data. Raw tables are never modified, so
  "before vs after cleaning" is always available.

### D12. Tools take names, not SQL
- **Chose:** tools such as `breakdown_by(metric, dimension, period_a, period_b)` take
  names from the approved semantic layer and build the SQL themselves. Dimensions in
  another table are joined through an approved relationship, reduced to one row per
  key first so a join can never double count. Arithmetic (change, share of change,
  count vs average effect) happens in Python. `run_sql` is the escape hatch.
- **Why:** template SQL is written and tested once, so its numbers are consistent.
  The AI can only pick from names that exist, which removes a whole class of
  hallucinated columns.

### D15. Findings cite tool-call ids, and code checks every number
- **Chose:** each finding lists its numbers with the id of the tool result they came
  from. `core/provenance.py` checks each one appears in that result (allowing small
  rounding) and that numbers written in the text are listed. Problems go back to
  Claude once; anything still wrong is shown to you, flagged, never hidden.
- **Why:** "no number is invented" becomes something code enforces, not a hope.

### D47. Calculated numbers name their inputs, and each kind of problem has its own fix chance
- **Chose:** a number no tool returned may be listed with one simple calculation
  (difference, % change, share, ratio, sum) and its inputs. Code finds each input in its
  tool result, repeats the arithmetic and shows it under "Show sources" (107 - 193 = -86).
  The answer and the data notes are checked like the findings. Claude gets one chance to
  fix the format, one for the numbers and one for the writing. Counts must match exactly
  or be a true rounding. The log keeps the rows of every tool result.
- **Considered:** letting code search for any pair of numbers that gives the untraced one.
- **Why:** in a real run a formatting slip used up the only fix chance, so 11 correct
  numbers were shown as untraced. Searching for a match proves little, because among a
  dozen numbers some pair gives almost any percentage by luck; it is used only as a hint.
- **Limit:** the check proves where a number came from, not that the sentence describes it
  correctly ("total MRR fell 26%" when 26% is one segment). That is what D48 is for.

### D48. "Question this": Claude proposes a correction, code checks it, you decide
- **Chose:** a button on every finding. Code runs the analysis's queries again and stops if
  the data has changed. Claude then gets a fresh, short conversation with the finding, its
  sources and their SQL, up to 5 new queries, and must answer correct, wrong or can't tell.
  A correction must pass the same number check; you see before and after and accept or reject.
- **Considered:** letting Claude apply its own corrections; reusing the analysis conversation.
- **Why:** models tend to agree when challenged, so a silent fix could replace a right number
  with a wrong one. A fresh conversation is cheaper and isn't anchored on defending its work.

### D20. The report's words use placeholders, not numbers
- **Chose:** code builds a numbers list (traced finding numbers and KPI values, each
  with a key like n3). Claude writes "Revenue changed by {n3}"; code fills in the value
  and flags any unknown placeholder or any digit typed by hand. One retry, then
  remaining problems are shown at checkpoint 4.
- **Considered:** letting Claude write numbers and checking them afterwards.
- **Why:** the summary is new text, so it is where invented or mis-rounded numbers
  would slip in. A mail merge makes that impossible by construction, and the check
  catches the rare case where Claude (or the reviewer) types a digit anyway.


## The semantic layer and the AI's role

### D10. Code checks the AI's semantic layer before you see it
- **Chose:** every column, join, metric and date rule Claude proposes is tested
  against the real database. Metric SQL must pass the SQL guard and return one
  number. Join match rates are measured by code. If there are errors, Claude gets
  one retry with the exact error messages; then you review.
- **Why:** you review a proposal that is already known to run, and the time you
  spend goes on business meaning, not typos.

### D29. Claude helps define metrics and answer questions, but never edits
- **Chose:** a plain-English "add or edit a metric" box (Haiku proposes feasible /
  caveats / not possible plus the definition; code runs the guard, the semantic checks
  and a sample value; you add it) and a read-only "Ask Claude" box at each checkpoint.
  Info icons explain every term a reviewer judges.
- **Why:** metric definitions are business knowledge, so the analyst should be able to
  write them in words, while code still proves the SQL runs and is safe. Answers that
  can't change anything keep every decision with the human.


## Data quality and cleaning

### D6. Data quality checks are code, explanations are AI
- **Chose:** fixed checks in `core/dq_checks.py` count every problem.
  The AI only explains and ranks them.
- **Why:** counting has one right answer and must be repeatable. An AI might
  give a different count each time; code never does.

### D7. Checks are generic, business rules are inputs
- **Chose:** checks find what to test from column types and names (numbers,
  dates, columns ending in `_id`). Rules code can't guess (a delivery can't be
  before its order) are passed in as `DateOrderRule` objects.
- **Why:** the app must work for any industry. The semantic layer (AI plus
  your review) proposes these rules instead of us hard-coding them.

### D49. An id that repeats with a line number is not a duplicate
- **Chose:** before reporting duplicate ids, code looks for a whole-number column that runs
  1, 2, 3 within each id (at least 99% of ids, at least 10 repeated ones, never the same
  number twice). If there is one, the row's key is the pair, and nothing is reported.
- **Considered:** recognising names such as "sequential" or "line"; raising the 95% threshold.
- **Why:** in the public Olist data, 2,961 orders paid in several parts were reported as
  high-severity duplicates, and "exclude" would have deleted real payments. Values are safer
  evidence than names, and genuine duplicate ids are still found.

### D8. A simple, explainable quality score
- **Chose:** `100 x (1 - weighted bad cells / total cells)`, with weights
  high 1.0, medium 0.5, low 0.25.
- **Why:** anyone can recompute it by hand from the report. It is computed by
  code and shown with its breakdown, never estimated by the AI.
- **Limitation:** because it is per cell, a few hundred bad rows in a 50,000-row
  table still scores above 99. Read it alongside the issue list, not instead of it.

### D11. Cleaning steps read from {input} and keep the table's shape
- **Chose:** each step is one SELECT from the placeholder `{input}`, returning the
  same columns. Steps for a table chain: `orders -> clean_orders_s1 -> clean_orders_s2
  -> clean_orders`. Revert = mark the step reverted and rebuild everything from raw.
- **Considered:** UPDATE/DELETE statements on a copy; patching only the affected tables.
- **Why:** a SELECT can be checked by the same guard as any query, previewed without
  writing, and replayed in any order. Rebuilding from scratch can't leave a
  half-undone state, and takes about a second at this size.

### D28. Every quality issue gets an action you choose (amends D11)
- **Chose:** each check writes a row condition for the rows it counted (t."city" IS
  NULL). At checkpoint 2 you pick exclude / keep and flag / fill with a default / your
  own SQL / leave, and code writes the SQL, previews its impact and adds it as a step
  (u1, u2, ...) after Claude's steps. "Keep and flag" may add one true/false column
  named dq_flag_..., the one checked exception to D11's "same columns" rule.
- **Why:** issues Claude left alone had no button, so the only fix was editing raw files.
  Writing the SQL from the check's own condition means the action hits exactly the rows
  that were counted.

### D36. Claude recommends a fix per quality issue; you still decide (amends D28)
- **Chose:** the quality agent suggests leave / exclude / flag / fill with a reason; code
  keeps it only if that action makes sense for the issue; checkpoint 2 pre-selects it
  unless Claude's own cleaning step already covers the issue. A choice to leave it is
  remembered.
- **Why:** every issue defaulting to "Leave" made the reviewer do all the thinking.


## The analytics agent

### D14. A hand-written agent loop with hard limits
- **Chose:** a plain `while` loop in `agents/analytics_agent.py`: Claude asks for a
  tool, code runs it through `run_tool()`, the result goes back with an id (t1, t2,
  ...), until Claude calls `submit_findings`. Limits: 10 tool calls, a budget cap,
  one reminder if Claude stops without submitting, one round to fix findings.
- **Considered:** the SDK's tool runner (writes the loop for you); an agent framework.
- **Why:** every rule we care about (step cap, budget, error feedback, provenance
  check before accepting findings) is a few visible lines in our own loop. Easier
  to explain and debug than hooks inside someone else's loop.

### D27. The step cap scales with the plan; Continue resumes the conversation
- **Chose:** cap = 2 x (plan steps + analyst instructions) + 3, between 6 and 30. The
  agent works through the analyst's instructions first, lists what it didn't reach in
  `unanswered`, and a Continue button adds 6 calls to the same conversation, with a cost
  estimate from the average cost per call so far.
- **Considered:** a bigger fixed cap.
- **Why:** the first live run hit the fixed 10-call cap with the analyst's own steps
  unanswered. The budget cap stays the real cost guard, and nothing is dropped silently.

### D32. Filters on every metric tool, so the agent can drill in
- **Chose:** compare_periods, breakdown_by, decompose_metric, trend and top_n take
  optional filters ({"city": "Pune"}); breakdown_by can also split each segment's change
  into volume and value. A dimension from another table is joined in the same safe way
  as the breakdown dimension.
- **Why:** "Pune fell" is a fact; "Pune orders handled by other partners held steady" is
  a cause. Without filters the agent fell back on run_sql or stitched numbers from
  separate comparisons, which read as guesswork.


## How the analysis thinks

### D31. Contributions in percentage points, not "share of the change"
- **Chose:** a breakdown gives each segment's change as points of the starting total
  (Pune -8.7M on 87.5M = -9.9 pts), plus "the total without the biggest mover"
  ("without Pune, revenue would have grown 4.2%"). The driver lines under tables are
  written by code in that language.
- **Considered:** share of the net change (the first approach).
- **Why:** shares go past 100% whenever segments move in opposite directions ("149% of
  the change"), which reads as a mistake. Points always add up to the headline % and are
  how finance teams talk. Devansh flagged it after the first live runs.

### D38. Every change is split into where the losses and the gains came from
- **Chose:** breakdown_by also returns each falling segment's share of all losses and
  each growing segment's share of all gains (each adds up to 100%), plus how much the
  gains made back. Every breakdown finding shows a "Where the losses came from" and a
  "Where the gains came from" table side by side (app, report, and their own deck
  slide). Effects on the total are shown as a plain % ("-9.9%"), never "pts". Breakdown
  tables get an "Other (n)" row so the visible rows add up to the Total. Code drops the
  sign after "fell"/"grew" so the report never says "fell -6.4%".
- **Why:** Devansh's review of the sample report: "of the cities that dropped, what is
  the percentage contribution of each to the total drop?" These are the first questions
  any manager asks, so they're built in instead of left to the agent. A pie only fits a
  losses-only or gains-only split; the deck uses tables and the waterfall.

### D34. The kind of question decides the framing
- **Chose:** the plan records a question type (driver, comparison, trend, snapshot),
  editable at checkpoint 3. It reaches the agent (which tools and lens to use), the
  chart defaults (a bridge for driver questions, a ranking for comparisons, a line with
  its turning point for trends) and the viz prompt.
- **Why:** one fixed formula made every answer look the same. Analysts pick the
  explanation to fit the question.

### D23. KPI cards compare the latest complete months
- **Chose:** up to four metrics from the semantic layer (totals first), last complete
  month vs the month before, computed by the same `compare_periods` tool.
- **Why:** a half month compared with a full month always looks like a collapse. Using
  the existing tool means KPI numbers are logged and carry their SQL like any other.

### D46. The statistical lens: checks that change confidence, not extra angles
Statistics answer "can we trust this?", so they are chosen at the plan step by question type (at most 3,
editable at checkpoint 3) and run on the main change and the main driver only, which avoids fishing for
chance "significant" results. A check changes a finding's confidence and wording; it becomes a finding of
its own only when it changes the answer (calendar or mix explains the change, the result disappears
without extreme values, a cohort retains far worse). 'Established' needs check_change to say the change is
beyond normal variation wherever it can be tested. The maths lives in core/stats.py (no new libraries;
the t distribution is written out and checked against Excel), SQL supplies only aggregates because the
guard caps rows at 1,000. Monthly data with one date per period is not tested; expected_range compares it
with earlier periods instead. Unusual values need two rules to agree (IQR 3x and robust z 3.5), with log
fences for lopsided positive columns so big-but-normal orders are not flagged.


## Writing and tables people can read

### D33. A house style checked by code
- **Chose:** prompts ask for conclusion first, third person, data notes instead of "I
  could not...". core/writing.py checks the findings and the report draft for first
  person, "% of the change" and filler phrases, and sends problems back once, in the same
  round as untraced numbers. What is left is shown as a warning; the reviewer decides.
- **Why:** prompts alone drift. A cheap code check makes the style a rule, the same way
  the provenance check makes "no invented numbers" a rule.

### D39. Names and periods written the way people write them
- **Chose:** one naming helper (core/naming.py) for every label in the app, report,
  deck, charts and dashboard: abbreviations stay in capitals (MRR, AOV, EMEA, Partner ID),
  from a built-in list plus any word the approved semantic layer writes in capitals.
  The style check flags "Mrr"/"mrr" in Claude's text. Weeks are written as the dates
  they cover ("5–11 Oct 2026"), never "w/c". A trend longer than six periods gets a
  summary table (start, peak, low, biggest move, latest) instead of a list; the chart
  shows every period.
- **Why:** Devansh's review: "w/c is weird and not intuitive", "MRR should be
  consistent", and a list of near-identical weekly numbers makes the reader do the maths.

### D40. Every table a person sees explains itself
- **Chose:** custom SQL must name its columns in words and carry a title (the tool refuses
  "n", "cnt", "win" and the like, and Claude retries); long results are pivoted into the
  usual comparison layout; a "chart" that only repeats the finding's own table is dropped;
  lowercase values are capitalised for display.
- **Why:** Devansh found a table with headers "win" and "n" shown twice. Readers should
  never need the SQL to read a table.

### D24. Findings tables are summaries; the audit trail is one click away
- **Chose:** each finding shows a small table built by code from the tool results it
  cites (Metric | Oct | Nov | Change | %, or the biggest segments), one-decimal
  percentages, and one driver line written by code ("92% of the drop came from fewer
  orders"). The list of numbers with their tool call ids moves into "Show sources".
- **Considered:** keeping the numbers list as the main table.
- **Why:** a reader wants the answer first and the proof on request. The table uses
  only tool-result numbers, so nothing new can be invented, and the proof is still there.


## Human review

### D22. Checkpoint 4: you sign off what goes to management
- **Chose:** before the report is built you can drop findings, choose each chart, edit
  the words (re-checked the same way as Claude's) or ask for a new draft with feedback.
  The decision, what was dropped and any open problems are logged.
- **Why:** the reviewer stays accountable for the conclusions, the same reason cleaning
  needs approval. Edits are flagged rather than blocked, because the human decides.

### D30. Going back: warn only where a change makes later steps stale
- **Chose:** finished steps are clickable in the sidebar; viewing is free. Approving a
  step again with no change moves on without redoing anything. A real change warns,
  names the later steps it clears (semantic layer → everything after; cleaning →
  findings and report, plan kept; plan → findings and report; findings → report), and
  only clears them after you say yes. Earlier choices are pre-filled; it is logged.
- **Why:** the same rule as a data pipeline: a change upstream makes downstream stale.
  The app never shows findings built on definitions that no longer exist, and looking
  never loses work.

### D41. Analyses are kept, not replaced
- **Chose:** a follow-up, a new question or a change to the plan or cleaning saves the
  current analysis with its report and deck (report_1, report_2 ...). A combined report
  and deck can be built from findings picked across analyses, with no new AI text.
- **Why:** people want the first report and the follow-ups, and to reuse charts across them.

### D43. Claude can propose the combined report's storyline; you approve it
- **Chose:** two ways to combine analyses: pick the order yourself, or let Claude propose
  a storyline (main question, one story or separate topics, order, a role and a lead-in
  per finding, what to leave out and why). Code checks the plan (every finding exists, used
  once, none missed, no typed numbers) with one retry; you edit and approve it before the
  report is built. Left-out findings appear as "Also checked" in the data notes. Separate
  topics become an Overview tab plus a tab per topic, and a divider slide per topic.
- **Why:** a combined report should read as one story, not stapled pages; but deciding
  what the story is stays with the reviewer, as at every other checkpoint.

### D37. A second demo dataset; no autonomous mode
- **Chose:** a SaaS subscription demo (accounts, MRR invoices, weekly usage, tickets)
  with its own planted story and quality issues, loaded through the unchanged pipeline.
  The planned Supervised/Autonomous toggle was dropped.
- **Why:** the SaaS demo proves the tool is domain-agnostic. Devansh's view on the
  toggle: an AI can't analyse well without the reviewer's context, so the checkpoints stay.


## Outputs: report, deck, dashboard

### D19. Claude picks charts; code checks and draws them
- **Chose:** Claude returns a `ChartSpec` per finding (chart type, which tool result,
  which columns). `dashboard/charts.py` checks it against the real result (does the
  result exist, does the finding cite it, are the columns real and numeric) and draws
  it with Plotly from that result's rows. A failed pick falls back to code's default
  chart for that kind of result.
- **Considered:** letting Claude write Plotly code; code-only charts.
- **Why:** generated code would have to be executed and could plot numbers that never
  came from a query. Code-only charts work, but don't know the point of the finding;
  Claude's pick and headline-style title do.

### D21. A self-contained HTML report, PDF via the browser
- **Chose:** a Jinja2 template filled by code, with the Plotly library inside the file
  (about 5 MB), so it opens offline and can be emailed. Ctrl+P / Cmd+P saves a PDF.
- **Considered:** ReportLab or WeasyPrint PDFs; loading Plotly from the internet (CDN).
- **Why:** PDF libraries are fiddly and lose the interactive charts. A CDN link makes
  the file small, but the charts vanish without internet access.

### D25. Exports are built by code from what was approved
- **Chose:** Export to PowerPoint (python-pptx) and an offline dashboard HTML file,
  both built from the approved findings, charts and semantic layer, with no AI call.
  Slide charts are native PowerPoint charts drawn from the same tool-result rows.
  Per-chart PNGs come from the chart toolbar's camera icon (scale 2, named after the chart).
- **Considered:** chart images rendered on the server (kaleido); a hosted dashboard.
- **Why:** server-side images need a headless Chrome installed, which is fragile on a
  laptop; native charts stay editable and carry their data. A file needs no server or
  accounts and still uses only approved definitions.

### D26. The dashboard adds up a pre-computed cube
- **Chose:** code pre-aggregates each metric per month x (up to 3) dimension values,
  folding all but the top 8 values into "Other", and the page only adds those totals up.
  AVG(x) metrics are stored as SUM(x) and COUNT(x); other non-additive metrics (distinct
  counts, ratios) are shown for the whole data only, and the page says so.
- **Why:** filtering needs a database or a summary. Sums and counts add up exactly; a
  distinct count does not (one customer in two cities), so it is never filtered rather
  than shown wrong.

### D42. The dashboard is a multi-page report, and the app shares the house style
- **Chose:** one dashboard tab per table with metrics over time, an Overview and a Data
  quality tab; code-written takeaway lines; a month picker. The Streamlit app gets the same
  palette and font through its theme file, plus a little CSS on stable hooks only.
- **Why:** a single page of bare charts didn't say anything; heavy CSS would break on
  Streamlit updates.

### D35. One visual system for app, report, dashboard and deck
- **Chose:** a muted palette (navy for totals, slate grey for context, one highlight
  colour for the thing that matters), charts sized to their number of bars, months as
  "Oct 2026", bridges from the old total to the new one, no pies. The PowerPoint export
  was rebuilt as a business deck: action titles, one message per slide, an executive
  summary with three takeaways, next steps and an appendix.
- **Why:** Devansh judged the first deck "poorly generated". Consistency and one clear
  highlight are what make output look professional rather than automatic.

### D44. The deck follows the reviewer's case-study style
- **Chose:** Space Grotesk titles and Inter text, one size scale, warm paper background,
  navy and one orange, small orange labels over titles, white and dark cards. Text heights
  are estimated so blocks never overlap; positions are whole EMUs.
- **Why:** the first deck had overlaps, a table off the margin and inconsistent sizes.

### D45. One look for the deck, the HTML report and the dashboard
The HTML report, the combined report and the dashboard now use the deck's design: paper background,
navy, one orange highlight, Space Grotesk headings and Inter text. The fonts are embedded in each file
(about 115 KB, SIL Open Font License) so pages look the same offline or printed. Charts in the app,
report and dashboard share one palette (dashboard/charts.py). Bar charts keep their bar-count width
as a maximum, so they shrink to fit a narrower card instead of spilling out of it.


## Cost controls

### D16. Prompt caching only where the same prompt is re-sent
- **Chose:** automatic caching (`cache_control` on the request) in the agent loop
  only. Tools and system text are identical on every turn, and the conversation only
  grows at the end, so each turn reads the earlier turns from the cache.
- **Considered:** caching every call.
- **Why:** a cache write costs 25% more than normal input. The one-shot steps send a
  different prompt each time, so caching them would add cost and save nothing.

### D17. Claude reads a trimmed copy of each tool result
- **Chose:** `result_for_ai()` sends at most 20 rows and about 6,000 characters,
  without the SQL. The full result is kept for the app, the log and the provenance check.
- **Why:** every result stays in the conversation and is re-sent on each later turn,
  so an oversized result is paid for many times over.

### D18. A per-run budget cap and a model switch
- **Chose:** every Claude call checks the run's spend first (default cap $1.00,
  editable in the sidebar); the agent is told to wrap up at 80% and stopped at 100%.
  The plan and the agent loop run on Haiku 5.5 (the default) or Sonnet 5.5, picked in the sidebar.
  Sonnet requests ask for the API's automatic fallback model if Sonnet declines.
- **Why:** a looping agent or a bug can never run up a large bill. Haiku is about
  20x cheaper for building and testing; Sonnet reasons better for the real demo.
