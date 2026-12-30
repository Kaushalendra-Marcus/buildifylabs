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


## Production verification for da34d4a

GitHub recorded a successful production deployment for [da34d4a](https://github.com/Kaushalendra-Marcus/buildifylabs/commit/da34d4a9932831875ce7343688afa07c514c1594). The chat bundle served the updated timeout message. The production API reported healthy, version 1.2.0. Its health response does not expose a commit hash.

The live streaming API passed all 14 result checks on a dedicated account with the fixture uploaded as CSV. Median time to the final answer was about 2.05 seconds, including network time. Each supported request produced one visual. The unsupported churn question returned no data or chart. The upload was removed after testing. The account and query history remain.

| # | Production question | Result | Response (s) |
|---|---|---|---:|
| 1 | What is the total revenue? | Pass (metric) | 3.85 |
| 2 | Show revenue by region | Pass (bar) | 2.65 |
| 3 | Which region has the highest revenue? | Pass (metric) | 3.86 |
| 4 | Revenue by product | Pass (bar) | 1.90 |
| 5 | How many orders are there? | Pass (metric) | 1.94 |
| 6 | What is the average number of units per order? | Pass (metric) | 1.91 |
| 7 | What was the total revenue in the East region? | Pass (metric) | 1.97 |
| 8 | Which product sold the most units? | Pass (metric) | 2.12 |
| 9 | What was the total revenue in the last 7 days? | Pass (metric) | 1.95 |
| 10 | What is the customer churn rate? | Pass (declined) | 2.07 |
| 11 | Show a bar chart of total revenue by region | Pass (bar) | 2.12 |
| 12 | Show that as a pie chart | Pass (pie) | 1.48 |
| 13 | Show a line chart of daily revenue | Pass (line) | 2.04 |
| 14 | Show total units by product for the East region | Pass (bar) | 2.32 |

### Live web checks

The production API returned eight answers with in-range citation markers. Two population charts and the planet comparison matched all 13 source values. A separate production browser check confirmed the five Brazil table values, the bar rendering and the World Bank citation destination.

| Request | Finding |
|---|---|
| India population, 2018–2022 | All five observations matched the [World Bank dataset](https://api.worldbank.org/v2/country/IND/indicator/SP.POP.TOTL?format=json&per_page=100). |
| What about Brazil? | The country changed and the years stayed the same. All five values matched the [World Bank dataset](https://api.worldbank.org/v2/country/BRA/indicator/SP.POP.TOTL?format=json&per_page=100). |
| Show that as a bar chart | Data and citation stayed unchanged. The browser lost the Line option. |
| Equatorial radii of Jupiter, Saturn and Neptune | All three bars matched [NASA JPL](https://ssd.jpl.nasa.gov/planets/phys_par.html). |
| Closest to Saturn in radius | The answer correctly chose Jupiter with a difference of 11,224 km. |
| Curiosity landing | Date, time zone and crater matched [NASA JPL](https://www.jpl.nasa.gov/missions/mars-science-laboratory-curiosity-rover-msl/). A separate automated HTTP request returned 403. |
| Apple fiscal 2023 net sales | The answer rounded correctly to $383.3 billion and cited a third-party page. Verified against the [SEC filing](https://www.sec.gov/Archives/edgar/data/320193/000032019323000106/R25.htm). |
| Louvre opening | The answer cited a travel site. The date matched the [museum's history](https://www.louvre.fr/en/explore/the-palace/italian-painting-in-perspective). |

### Local fixes pending deployment

An additional three-message CSV test switched regional sales from bars to a table and then to a pie chart. Each format change returned three cards, and the table changed row order. Local regression tests now require one visual with the same SQL and ordered values. The browser component test covers returning from chronological bars to a line. Citation tests cover duplicate page URLs and prioritizing an SEC filing over a mirror or exhibit. Rerun these checks after release.

## Production verification for 817f6c1

GitHub marked the production deployment successful. Vercel served the chat page and the backend health check reported version 1.2.0. The health endpoint does not expose a commit hash, so the backend check relied on observed behavior.

All 14 golden CSV cases passed through the deployed streaming endpoint. Median response time was 2.05 seconds. The extra regional sales sequence returned one visual per turn and preserved ordering from bar to table to pie. The daily revenue change was correct but produced two cards. The test upload was deleted. The isolated QA account and its query history remain.

### Live web checks

Nine of ten requests returned correct answers with valid citation numbers. One asked for unnecessary clarification. Citation accessibility was checked separately.

| Requests | Production result |
| --- | --- |
| Japan life expectancy, 2017–2021 → France → table → bar | All four passed. Ten values matched the World Bank series for [Japan](https://api.worldbank.org/v2/country/JPN/indicator/SP.DYN.LE00.IN?format=json&per_page=100) and [France](https://api.worldbank.org/v2/country/FRA/indicator/SP.DYN.LE00.IN?format=json&per_page=100). A separate browser check switched France from bar to line to table and opened the correct citation. |
| How much did it change from 2017 to 2021? | Asked for the metric and entity already present in the France series. |
| Compare three planetary diameters → closest to Mars | Both passed. The three values and Mercury’s 1,900.2 km difference matched [JPL](https://ssd.jpl.nasa.gov/planets/phys_par.html). |
| Voyager 1 entering interstellar space | The date matched [NASA](https://voyager.gsfc.nasa.gov/mission.html). |
| Alphabet FY2023 revenue | The rounded amount matched the [SEC filing](https://www.sec.gov/Archives/edgar/data/1652044/000165204424000022/R41.htm). The cited mirror returned HTTP 403 on a separate request. |
| Sydney Opera House opening | The date and opening dignitary matched the [venue’s history](https://www.sydneyoperahouse.com/our-story/50-years-extraordinary-moments). |

### Local verification pending deployment

The patched app reused the displayed France series and original citation, reporting a decrease of 0.25 years. Public series values retain their underlying precision while the UI rounds long decimals. Annual filing searches now include a parallel SEC lookup unless the user specified another publisher. Nine web checks passed immediately. The Alphabet lookup timed out on the first run and cited the SEC directly on retry.

All 14 CSV cases, 905 backend tests and 247 frontend tests passed locally. Frontend lint and production build passed. The frontend suite ran with one worker after timeouts during concurrent verification.
