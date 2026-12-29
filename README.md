# Effica AI Multi-Client Website Audit

GitHub Actions + Python tool for auditing multiple client websites.

## Features
- Reads enabled websites from `clients.csv`
- Opens each site with Playwright Chromium
- Captures desktop and mobile full-page screenshots
- Checks HTTP status and browser navigation time
- Requests mobile Lighthouse scores from Google PageSpeed Insights
- Optional Claude AI visual review
- Creates one PDF report per client
- Appends client-wise history to `data/audit_history.csv`
- GitHub Actions uploads reports as artifacts and commits history CSV

## 1. Add your websites

Edit `clients.csv`:

```csv
client_name,url,enabled
Effica AI,https://www.effica.in,true
Client One,https://client-one.example,true
Client Two,https://client-two.example,false
```

Set `enabled` to `true` or `false`.

## 2. Add GitHub secrets

Repository → Settings → Secrets and variables → Actions → New repository secret:

- `PSI_API_KEY` — Google PageSpeed Insights API key (optional; scores are skipped if missing or API rejects the request)
- `ANTHROPIC_API_KEY` — Anthropic API key (optional; AI review is skipped if missing)

Never commit API keys into files.

Optional repository variable:
- `ANTHROPIC_MODEL` — model identifier available to your Anthropic account. If omitted, the script uses `claude-sonnet-4-5-20250929`.

## 3. Run

Commit the files, then open Actions → Effica AI Multi-Client Website Audit → Run workflow.

The scheduled workflow runs weekly on Monday at 02:00 UTC (07:30 India time). To run daily, change the cron expression in `.github/workflows/audit.yml` to `0 2 * * *`.

## 4. Get reports

Open the completed workflow run and download the `effica-client-audit-reports` artifact. It contains each client's PDF and screenshots, plus the history CSV.

The history CSV is committed to the repository by GitHub Actions. The workflow therefore needs `contents: write` permission. If your organization blocks workflow pushes, disable the history commit step and use artifacts or external storage instead.

## Important notes
- PageSpeed API 403 errors are recorded as notes; they do not stop the other audit steps.
- A missing API key skips the corresponding optional service.
- AI visual review is evidence-based but can still make mistakes; review recommendations before sending reports to clients.
- The browser check is not a full functional test of forms, checkout, login, or every interactive state.
- Audit only websites you own or have permission to assess.
- Each client is processed separately. A failed client's browser capture does not prevent later clients from being audited.
- GitHub Actions scheduled runs can be delayed. Large client lists can take time and may incur API costs.


## Hourly website status monitoring

A separate workflow, `.github/workflows/hourly-monitor.yml`, runs Playwright status checks for all enabled websites every hour at minute 15 UTC. It appends results to `data/status_history.csv` and commits that file to the repository.

The full design audit (`audit.yml`) runs weekly to control PageSpeed and Claude API usage. You can run either workflow manually from the Actions tab.
"# AI-Multi-Client-Site-Audit" 
