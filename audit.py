import csv
import os
import re
import sys
import json
import time
import hashlib
import traceback
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Image, Table, TableStyle,
    PageBreak, KeepTogether
)

ROOT = Path(__file__).resolve().parent
CLIENTS_FILE = ROOT / "clients.csv"
HISTORY_FILE = ROOT / "data" / "audit_history.csv"
REPORTS_DIR = ROOT / "reports"
PSI_URL = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"
CATEGORIES = ["performance", "accessibility", "best-practices", "seo"]
TIMEOUT_MS = int(os.getenv("PAGE_TIMEOUT_MS", "60000"))
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-5-20250929")

HISTORY_COLUMNS = [
    "timestamp_utc", "client_name", "url", "http_status",
    "website_status", "page_title", "load_seconds",
    "performance", "accessibility", "best_practices", "seo",
    "report_file", "error"
]

def safe_name(value):
    value = re.sub(r"[^A-Za-z0-9_-]+", "_", value.strip())
    return value.strip("_")[:70] or "client"

def valid_url(url):
    parsed = urlparse(url.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)

def load_clients():
    if not CLIENTS_FILE.exists():
        raise FileNotFoundError("clients.csv was not found.")
    clients = []
    with CLIENTS_FILE.open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        required = {"client_name", "url"}
        if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
            raise ValueError("clients.csv must contain client_name,url columns.")
        for row in reader:
            name = (row.get("client_name") or "").strip()
            url = (row.get("url") or "").strip()
            enabled = (row.get("enabled") or "true").strip().lower()
            if not name or not url or enabled not in ("true", "1", "yes", "y"):
                continue
            if not valid_url(url):
                print(f"[SKIP] Invalid URL for {name}: {url}")
                continue
            clients.append({"client_name": name, "url": url})
    return clients

def capture_site(url, output_dir):
    result = {
        "http_status": "",
        "website_status": "DOWN",
        "page_title": "",
        "load_seconds": "",
        "desktop_path": None,
        "mobile_path": None,
        "error": ""
    }
    output_dir.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            configurations = [
                ("desktop", {"viewport": {"width": 1366, "height": 900}}),
                ("mobile", {
                    "viewport": {"width": 390, "height": 844},
                    "device_scale_factor": 1,
                    "is_mobile": True,
                    "has_touch": True
                })
            ]
            for device_name, context_options in configurations:
                context = browser.new_context(**context_options)
                page = context.new_page()
                start = time.monotonic()
                try:
                    response = page.goto(
                        url,
                        wait_until="domcontentloaded",
                        timeout=TIMEOUT_MS
                    )
                    elapsed = round(time.monotonic() - start, 2)
                    if device_name == "desktop":
                        result["load_seconds"] = elapsed
                        if response:
                            result["http_status"] = response.status
                            result["website_status"] = (
                                "UP" if 200 <= response.status < 400 else "DOWN"
                            )
                        result["page_title"] = page.title()
                    page.wait_for_timeout(1500)
                    shot_path = output_dir / f"{device_name}.jpg"
                    page.screenshot(path=str(shot_path), type="jpeg", quality=78, full_page=True)
                    result[f"{device_name}_path"] = shot_path
                except Exception as exc:
                    if device_name == "desktop":
                        result["error"] = f"Browser navigation failed: {exc}"
                    print(f"[WARN] {device_name} capture failed for {url}: {exc}")
                finally:
                    context.close()
        finally:
            browser.close()
    return result

def run_pagespeed(url):
    api_key = os.getenv("PSI_API_KEY", "").strip()
    if not api_key:
        return {}, ["PSI_API_KEY is not configured; PageSpeed audit skipped."], "API key missing"

    params = [("url", url), ("strategy", "mobile"), ("key", api_key)]
    params.extend(("category", category) for category in CATEGORIES)
    try:
        response = requests.get(PSI_URL, params=params, timeout=150)
        if not response.ok:
            try:
                detail = response.json().get("error", {}).get("message", response.text[:500])
            except ValueError:
                detail = response.text[:500]
            return {}, [f"PageSpeed API returned HTTP {response.status_code}: {detail}"], f"HTTP {response.status_code}"
        lighthouse = response.json()["lighthouseResult"]
        scores = {}
        for name, category in lighthouse.get("categories", {}).items():
            score = category.get("score")
            if score is not None:
                scores[name] = round(score * 100)
        failed = []
        audits = lighthouse.get("audits", {})
        for category_name in ("accessibility", "seo"):
            category = lighthouse.get("categories", {}).get(category_name, {})
            for audit_ref in category.get("auditRefs", []):
                audit = audits.get(audit_ref.get("id"), {})
                if audit.get("score") == 0:
                    failed.append(audit.get("title", audit_ref.get("id", "Unknown audit")))
        return scores, failed, ""
    except Exception as exc:
        return {}, [f"PageSpeed request failed: {exc}"], str(exc)

def run_ai_review(url, client_name, scores, failed, desktop_path, mobile_path):
    api_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        return "Claude AI review skipped because ANTHROPIC_API_KEY is not configured."

    try:
        import anthropic
        client = anthropic.Anthropic(api_key=api_key)
        content = []
        for label, path in (("Desktop", desktop_path), ("Mobile", mobile_path)):
            if path and Path(path).exists():
                import base64
                encoded = base64.b64encode(Path(path).read_bytes()).decode("utf-8")
                content.append({"type": "text", "text": f"{label} full-page screenshot:"})
                content.append({
                    "type": "image",
                    "source": {"type": "base64", "media_type": "image/jpeg", "data": encoded}
                })
        content.append({
            "type": "text",
            "text": (
                f"Client: {client_name}\nWebsite: {url}\n"
                f"Lighthouse scores: {json.dumps(scores)}\n"
                f"Failed audits: {json.dumps(failed)}\n\n"
                "Review only evidence visible in the screenshots or supported by the supplied audit results. "
                "Write: (1) up to five prioritized design/usability issues with evidence, "
                "(2) three practical recommendations, (3) two genuine strengths if visible, "
                "(4) a short professional summary for the client. "
                "Do not invent facts, do not claim to have tested functionality not shown, "
                "and distinguish unavailable audit data from a passing score."
            )
        })
        message = client.messages.create(
            model=ANTHROPIC_MODEL,
            max_tokens=2500,
            messages=[{"role": "user", "content": content}]
        )
        return "\n".join(block.text for block in message.content if getattr(block, "type", "") == "text")
    except Exception as exc:
        return f"Claude AI review failed: {exc}"

def build_pdf(client_name, url, audit, scores, failed, ai_text, output_path):
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(
        name="ReportTitle", parent=styles["Title"],
        alignment=TA_CENTER, textColor=colors.HexColor("#17324D"),
        fontSize=20, leading=24, spaceAfter=10
    ))
    styles.add(ParagraphStyle(
        name="SmallNote", parent=styles["BodyText"],
        fontSize=8, leading=11, textColor=colors.HexColor("#555555")
    ))
    story = [
        Paragraph("Website Audit Report", styles["ReportTitle"]),
        Paragraph(f"<b>Client:</b> {client_name}", styles["BodyText"]),
        Paragraph(f"<b>Website:</b> {url}", styles["BodyText"]),
        Paragraph(f"<b>Audit time (UTC):</b> {audit['timestamp']}", styles["BodyText"]),
        Spacer(1, 8),
    ]

    status_data = [
        ["Website status", str(audit.get("website_status", "Unknown"))],
        ["HTTP status", str(audit.get("http_status", "Not available"))],
        ["Page title", str(audit.get("page_title", "Not available"))],
        ["Browser load time", f"{audit.get('load_seconds', 'Not available')} seconds"],
    ]
    table = Table(status_data, colWidths=[45*mm, 125*mm])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0,0), (0,-1), colors.HexColor("#EAF0F6")),
        ("GRID", (0,0), (-1,-1), 0.4, colors.HexColor("#C8D2DC")),
        ("PADDING", (0,0), (-1,-1), 7),
        ("VALIGN", (0,0), (-1,-1), "TOP"),
    ]))
    story += [Paragraph("Website status", styles["Heading2"]), table, Spacer(1, 12)]

    story.append(Paragraph("Lighthouse scores (mobile)", styles["Heading2"]))
    if scores:
        score_rows = [["Category", "Score"]]
        labels = {
            "performance": "Performance",
            "accessibility": "Accessibility",
            "best-practices": "Best Practices",
            "seo": "SEO"
        }
        for key in CATEGORIES:
            score_rows.append([labels[key], f"{scores[key]}/100" if key in scores else "Not available"])
        score_table = Table(score_rows, colWidths=[100*mm, 70*mm])
        score_table.setStyle(TableStyle([
            ("BACKGROUND", (0,0), (-1,0), colors.HexColor("#17324D")),
            ("TEXTCOLOR", (0,0), (-1,0), colors.white),
            ("GRID", (0,0), (-1,-1), 0.4, colors.HexColor("#C8D2DC")),
            ("PADDING", (0,0), (-1,-1), 7),
        ]))
        story += [score_table, Spacer(1, 8)]
    else:
        story.append(Paragraph("PageSpeed scores unavailable. See notes below.", styles["BodyText"]))

    story.append(Paragraph("Failed checks / API notes", styles["Heading2"]))
    if failed:
        for item in failed:
            story.append(Paragraph(f"• {item}", styles["BodyText"]))
    else:
        story.append(Paragraph("No failed accessibility or SEO checks were returned.", styles["BodyText"]))

    for label, key in (("Desktop screenshot", "desktop_path"), ("Mobile screenshot", "mobile_path")):
        path = audit.get(key)
        if path and Path(path).exists():
            story += [PageBreak(), Paragraph(label, styles["Heading2"])]
            img = Image(str(path))
            img._restrictSize(170*mm, 235*mm)
            story.append(img)

    story += [PageBreak(), Paragraph("AI design review", styles["Heading2"])]
    for paragraph in ai_text.split("\n"):
        paragraph = paragraph.strip()
        if paragraph:
            safe = (paragraph.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
            story.append(Paragraph(safe, styles["BodyText"]))
            story.append(Spacer(1, 4))

    if audit.get("error"):
        story += [Spacer(1, 8), Paragraph("Technical notes", styles["Heading2"]),
                  Paragraph(audit["error"].replace("&", "&amp;"), styles["SmallNote"])]

    doc = SimpleDocTemplate(
        str(output_path), pagesize=A4,
        rightMargin=18*mm, leftMargin=18*mm,
        topMargin=16*mm, bottomMargin=16*mm
    )
    doc.build(story)

def append_history(row):
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    exists = HISTORY_FILE.exists()
    with HISTORY_FILE.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=HISTORY_COLUMNS)
        if not exists:
            writer.writeheader()
        writer.writerow({key: row.get(key, "") for key in HISTORY_COLUMNS})

def main():
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    clients = load_clients()
    if not clients:
        print("No enabled, valid clients found in clients.csv")
        sys.exit(1)

    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    print(f"Starting audit for {len(clients)} client(s) at {timestamp}")

    failures = 0
    for index, client in enumerate(clients, start=1):
        name, url = client["client_name"], client["url"]
        folder_name = safe_name(name)
        # Add URL hash so two clients with same display name do not overwrite each other.
        suffix = hashlib.sha1(url.encode("utf-8")).hexdigest()[:7]
        output_dir = REPORTS_DIR / f"{folder_name}_{suffix}"
        output_dir.mkdir(parents=True, exist_ok=True)
        print(f"\n[{index}/{len(clients)}] Auditing {name}: {url}")

        audit = {
            "timestamp": timestamp,
            "http_status": "",
            "website_status": "DOWN",
            "page_title": "",
            "load_seconds": "",
            "desktop_path": None,
            "mobile_path": None,
            "error": ""
        }
        scores, failed, psi_error = {}, [], ""
        ai_text = "AI review not run."

        try:
            audit.update(capture_site(url, output_dir))
        except Exception as exc:
            audit["error"] = f"Browser audit failed: {exc}"
            print(audit["error"])

        scores, failed, psi_error = run_pagespeed(url)
        if psi_error:
            print(f"[WARN] PageSpeed issue for {name}: {psi_error}")

        ai_text = run_ai_review(
            url, name, scores, failed,
            audit.get("desktop_path"), audit.get("mobile_path")
        )

        report_path = output_dir / "audit-report.pdf"
        try:
            build_pdf(name, url, audit, scores, failed, ai_text, report_path)
            print(f"[OK] PDF report: {report_path}")
        except Exception as exc:
            audit["error"] = (audit["error"] + " | " if audit["error"] else "") + f"PDF failed: {exc}"
            print(f"[ERROR] PDF generation failed: {exc}")
            failures += 1

        append_history({
            "timestamp_utc": timestamp,
            "client_name": name,
            "url": url,
            "http_status": audit.get("http_status", ""),
            "website_status": audit.get("website_status", "DOWN"),
            "page_title": audit.get("page_title", ""),
            "load_seconds": audit.get("load_seconds", ""),
            "performance": scores.get("performance", ""),
            "accessibility": scores.get("accessibility", ""),
            "best_practices": scores.get("best-practices", ""),
            "seo": scores.get("seo", ""),
            "report_file": str(report_path.relative_to(ROOT)),
            "error": audit.get("error", "") or psi_error
        })

    print(f"\nCompleted {len(clients)} client audit(s).")
    print(f"History saved to: {HISTORY_FILE}")
    if failures:
        sys.exit(1)

if __name__ == "__main__":
    main()
