# Golden chat audit

The baseline passed 12 of 14 result checks. The local patch passed 14 of 14. These scores measure the sales fixture, not overall production accuracy.

## Test setup

I uploaded the ten sales rows from `Backend/evals/sql_golden.jsonl` through the local API with PostgreSQL and the configured model provider. I added four cases from `Backend/evals/chat_visuals.jsonl`. Question 12 follows 11 in the same conversation. Each row represents one order. The last seven days end on March 12, the latest date in the file.

SQL scoring uses the repository's row matcher, including result count. Chart scoring checks the requested type and all label/value pairs, with chronological order required for the line. The unsupported question must return no SQL, data or chart. The score excludes wording, presentation and timing.

| # | Question | Expected | Baseline | Patched | Before (s) | After (s) |
|---|---|---|---|---|---:|---:|
| 1 | What is the total revenue? | 1,520 | Pass | Pass | 4.21 | 0.04 |
| 2 | Show revenue by region | North 550, East 500, West 470 | Pass | Pass | 15.19 | 0.02 |
| 3 | Which region has the highest revenue? | North only | Fail | Pass | 15.66 | 0.02 |
| 4 | Revenue by product | A 850, B 670 | Pass | Pass | 14.92 | 0.01 |
| 5 | How many orders are there? | 10 | Pass | Pass | 24.17 | 0.02 |
| 6 | What is the average number of units per order? | 15.2 | Pass | Pass | 8.69 | 0.01 |
| 7 | What was the total revenue in the East region? | 500 | Pass | Pass | 45.59 | 0.01 |
| 8 | Which product sold the most units? | A only | Fail | Pass | 13.25 | 0.01 |
| 9 | What was the total revenue in the last 7 days? | 720 | Pass | Pass | 19.36 | 0.01 |
| 10 | What is the customer churn rate? | Decline, no customer history | Pass | Pass | 0.61 | 1.24 |
| 11 | Show a bar chart of total revenue by region | Bar, North 550, East 500, West 470 | Pass | Pass | 0.02 | 0.01 |
| 12 | Show that as a pie chart | Pie, same three values | Pass | Pass | 15.33 | 0.01 |
| 13 | Show a line chart of daily revenue | Line, 10 observed dates, peak 300 on March 5 | Pass | Pass | 0.93 | 0.02 |
| 14 | Show total units by product for the East region | Bar, B 28, A 22 | Pass | Pass | 14.04 | 0.02 |

## Findings

* Questions 3 and 8 identified the right winners but returned all groups. The patch returns only first place and preserves ties.
* Question 7 incorrectly claimed the region field was missing while reporting the correct filtered total. The result now includes the applied filter. Simple summaries use one visual.
* Median local request time fell from 14.480 to 0.015 seconds in these runs. Baseline model retries included rate limiting. Thirteen patched questions avoided model calls. This small warm run does not predict production latency.
* On the deployed guest UI the World Bank population query showed five years, 2019 through 2023. Switching to a bar chart stayed on “Writing your answer” during observation. On the patched local API the follow-up preserved every value and citation. The client now stops waiting after two minutes, including for requests that are still generating.

## Release checks

Run `python -m pytest -q tests/test_chat_api.py -k 'golden_sales_chat or web_chart_change'` from Backend for offline regression coverage. The offline test simulates the unsupported SQL response. The PostgreSQL audit above used the actual provider.

The deployed guest session did not allow uploads. Repeat the suite after deployment with a signed-in test account. Check mobile chart labels and table scrolling, test large files and concurrent usage, and verify follow-ups across multiple datasets before treating this as production sign-off.
