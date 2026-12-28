# QA dashboard

The `QA dashboard` workflow publishes the latest full pytest report to GitHub Pages after CI passes on `main`.
It runs apart from CI, so a publishing problem never changes the CI result.
The report includes the run summary, test outcomes, category totals, and failure details.

Open [the QA dashboard](https://opengigantic.github.io/hachi/) to view the latest published run.
Each successful deployment replaces the previous report.

## Enable the site

The site exists only after a person who can change the repository settings turns it on.
Until then, the workflow publishes nothing and shows the warning "QA report not published".

Open the repository settings and select **Pages**.
Set the build and deployment source to **GitHub Actions**.
The workflow publishes the report after the next CI run that passes on `main`.

## Build the dashboard locally

Run pytest with QA metrics enabled to generate a full report.

```bash
uv run pytest -q --qa-metrics
uv run python scripts/build_qa_dashboard.py --report-dir reports --output-dir site
```

Open `site/index.html` in a browser.
