<div align="center">
  <img src="Frontend/public/logo.png" width="88" alt="" />
  <h1>Buildify Labs</h1>
  <p>Ask questions about spreadsheets, PDFs and the web. Explore the charts and check the evidence.</p>
  <p>
    <strong><a href="https://buildifylabs.vercel.app/">Open Buildify Labs</a></strong>
    · <a href="docs/demo/buildify-labs.mp4">Watch the 30-second demo</a>
    · <a href="docs/demo/sales.csv">Get the sample CSV</a>
    · <a href="#run-locally">Run locally</a>
  </p>
</div>

[![Buildify Labs chat showing monthly orders rising from 120 in January to 210 in June. Open the demo video.](docs/screenshots/ui-chat.png)](docs/demo/buildify-labs.mp4)

## Try the demo yourself

A store finished June with **90 more orders** than it had in January. Which channel accounted for most of the increase?

1. Download [sales.csv](docs/demo/sales.csv). It contains 18 rows covering six months and three sales channels.
2. Sign in and upload the file under **Data**. Use a fresh workspace because a new spreadsheet replaces the current queryable table. Guests can explore the app without uploading files.
3. Open **Chat**, select **Your data** and ask **“How did orders change from January to June?”** The monthly totals are 120, 140, 190, 165, 180 and 210. That’s a 75% increase overall, with a dip in April.
4. In the same conversation, ask **“Which channel drove the increase?”**

![Follow-up bar chart showing online growth of 60 orders, retail growth of 20 and wholesale growth of 10](docs/screenshots/ui-channels.png)

**Online accounted for two-thirds of the increase.** Open **Show the query** to check that the comparison uses June minus January for each channel. Summing all six months would answer a different question.

<details>
<summary>See the SQL behind the comparison</summary>

![Expanded query showing the January and June filter and grouping by channel](docs/screenshots/ui-query.png)

</details>

The [silent demo video](docs/demo/buildify-labs.mp4) and screenshots use the local frontend with prepared responses and synthetic data. Live answers may use different wording, SQL or charts.

## Choose your sources

| Mode | Example question | What to check |
| --- | --- | --- |
| **Your data** | Which region had the most returns last quarter? | Inspect the SQL and rows for a CSV or Excel file, or check the cited passages for a PDF. |
| **Live web** | What changed in the latest retail sales report? | Open the sources and compare publication dates with the reporting period. |
| **Both** | How does our growth compare with the industry? | Check that the business and industry figures cover the same dates and use the same units. |

Pin useful answers to **Reports** and open presentation mode to walk through the results with your team.

<details>
<summary>Explore the homepage, sign-in screen and workspace overview</summary>

![Buildify Labs homepage with sample questions](docs/screenshots/ui-landing.png)

![Sign-in screen with email and guest access](docs/screenshots/ui-signin.png)

![Workspace overview with a sample dataset and suggested questions](docs/screenshots/ui-overview.png)

</details>

## Run locally

Use Python 3.12, Node.js 22 and PostgreSQL with the `vector` extension available. Start both commands from the repository root in separate terminals. For an existing installation, keep your current environment files.

**Backend** · [Environment settings](docs/development.md#environment-reference)

```bash
cd Backend
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp -n .env.example .env
# Configure the database, JWT secret and provider credentials in .env before continuing.
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

**Frontend** · Set `VITE_API_BASE_URL=http://localhost:8000` in `Frontend/.env.local`.

```bash
cd Frontend
npm ci
cp -n .env.example .env.local
npm run dev
```

Open [localhost:5173](http://localhost:5173) and check [backend health](http://localhost:8000/health). If Vite selects another port, update the backend origin settings to match.

## Developer reference

The React and TypeScript frontend uses Recharts for visuals. FastAPI streams responses over server-sent events. The backend validates generated SQL before executing it against PostgreSQL.

- [Architecture](docs/development.md#architecture) · [Tech stack](docs/development.md#tech-stack) · [Repository layout](docs/development.md#repository-layout)
- [API reference](docs/development.md#api-reference) · [Security and privacy](docs/development.md#security-and-privacy)
- [Tests](docs/development.md#testing-and-quality) · [CI workflow](.github/workflows/ci.yml) · [Deployment](docs/development.md#deployment) · [Troubleshooting](docs/development.md#troubleshooting)

Before opening a pull request, update the relevant tests, keep the frontend types and backend schemas in sync, and run the [local checks](docs/development.md#commands). Keep credentials, private uploads and generated caches out of commits.
