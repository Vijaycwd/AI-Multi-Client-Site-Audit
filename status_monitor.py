import csv
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
CLIENTS_FILE = ROOT / "clients.csv"
HISTORY_FILE = ROOT / "data" / "status_history.csv"
FIELDS = ["timestamp_utc", "client_name", "url", "http_status", "website_status", "page_title", "error"]

def is_valid_url(url):
    parsed = urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)

def load_clients():
    clients = []
    with CLIENTS_FILE.open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            name = (row.get("client_name") or "").strip()
            url = (row.get("url") or "").strip()
            enabled = (row.get("enabled") or "true").strip().lower()
            if name and is_valid_url(url) and enabled in ("true", "1", "yes", "y"):
                clients.append((name, url))
    return clients

def main():
    clients = load_clients()
    if not clients:
        raise SystemExit("No enabled client websites found in clients.csv")

    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    new_file = not HISTORY_FILE.exists()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    with sync_playwright() as p:
        browser = p.chromium.launch()
        with HISTORY_FILE.open("a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDS)
            if new_file:
                writer.writeheader()

            for name, url in clients:
                status = ""
                title = ""
                website_status = "DOWN"
                error = ""
                page = browser.new_page()
                try:
                    response = page.goto(url, wait_until="domcontentloaded", timeout=45000)
                    if response:
                        status = response.status
                        website_status = "UP" if 200 <= status < 400 else "DOWN"
                    title = page.title()
                except Exception as exc:
                    error = str(exc)[:1000]
                finally:
                    page.close()

                row = {
                    "timestamp_utc": now,
                    "client_name": name,
                    "url": url,
                    "http_status": status,
                    "website_status": website_status,
                    "page_title": title,
                    "error": error
                }
                writer.writerow(row)
                print(f"{name}: {website_status} | HTTP {status or 'no response'} | {url}")

        browser.close()

if __name__ == "__main__":
    main()
