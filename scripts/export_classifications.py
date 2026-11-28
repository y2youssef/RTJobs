"""Read-only export of classified jobs for outside classifier work.

One prompt version (default: the current prompt), as classified and delivered:
the raw job, exactly what the model saw, its full classification, the channel
it went to (Telegram title, never the chat ID) and its share of the request
cost. Writes jobs.jsonl, jobs.csv (UTF-8 BOM so Excel reads Arabic), the
system prompt, schema, taxonomy and a README into --output.

Runs where the database and the channel map are, e.g. in the monitor container:
  docker cp scripts/export_classifications.py rtjobs-monitor-1:/tmp/
  docker exec -w /app -e PYTHONPATH=/app rtjobs-monitor-1 \
      python /tmp/export_classifications.py --output /tmp/export
  docker cp rtjobs-monitor-1:/tmp/export exports/<name>
"""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path
import shutil
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sqlite3

import requests
from config import DB_PATH, MARKUP_DIR, TELEGRAM_API_BASE_URL, TELEGRAM_CHAT_ID, TELEGRAM_TOKEN
from core import clock
from core.classify import Enricher, load_channels

# Not sent to the model (Enricher.prepare whitelists extra fields): a person's
# name has no place in a shared file.
_DROPPED_EXTRA = ("hiring_manager_name", "hiring_manager_role")

CSV_COLUMNS = ("job_id", "source", "posted_at", "title", "company", "job_family",
               "job_family_label", "specialization", "employer_sector", "routing_confidence",
               "needs_review", "seniority", "channel", "delivered_at", "repost",
               "cost_share_usd", "link", "description")


def channel_titles(families: dict) -> dict:
    """chat ID -> {title, family}: read-only getChat, family label if it fails."""
    titles = {}
    for family, chat_id in load_channels().items():
        title = families[family]
        try:
            response = requests.post(f"{TELEGRAM_API_BASE_URL}/bot{TELEGRAM_TOKEN}/getChat",
                                     json={"chat_id": chat_id}, timeout=15).json()
            title = (response.get("result") or {}).get("title") or title
        except (requests.RequestException, ValueError):
            pass
        titles[chat_id] = {"title": title, "family": family}
    return titles


def export(db: str, output: Path, version: str) -> dict:
    enricher = Enricher()
    families = enricher.taxonomy["job_families"]
    channels = channel_titles(families)
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    requests_cost = {row["request_id"]: (json.loads(row["usage_json"] or "{}").get("cost"),
                                         len(json.loads(row["job_ids"])))
                     for row in conn.execute("SELECT request_id, usage_json, job_ids FROM enrichment_requests "
                                             "WHERE state='ready'")}
    rows = conn.execute(
        "SELECT j.*, e.result_json, e.usage_json AS job_usage, e.model, e.version, e.updated_at AS classified_at"
        " FROM jobs j JOIN job_enrichments e ON e.job_id = j.id"
        " WHERE e.state='ready' AND e.version=? ORDER BY j.id", (version,)).fetchall()
    conn.close()

    output.mkdir(parents=True, exist_ok=True)
    stats = {"sources": Counter(), "confidence": Counter(), "review": 0, "cached": 0,
             "families": Counter(), "cost": 0.0, "batches": [], "channel_mismatch": 0}
    with (output / "jobs.jsonl").open("w", encoding="utf-8") as jsonl, \
            (output / "jobs.csv").open("w", encoding="utf-8-sig", newline="") as sheet:
        writer = csv.DictWriter(sheet, CSV_COLUMNS)
        writer.writeheader()
        for row in rows:
            extra = json.loads(row["extra"] or "{}")
            job = {"id": row["id"], "source": row["source"], "title": row["title"],
                   "company": row["company"], "description": row["description"], "extra": extra}
            model_input, _ = enricher.prepare(job)
            result = json.loads(row["result_json"])
            label = result["classification"]
            usage = json.loads(row["job_usage"] or "{}")
            cost, batch = requests_cost.get(usage.get("request_id"), (None, None))
            share = round(cost / batch, 8) if cost is not None and batch else None
            channel = channels.get(row["destination_chat_id"] or "")
            if channel is None:
                channel = {"title": "main channel" if row["destination_chat_id"] == str(TELEGRAM_CHAT_ID)
                           else "not delivered" if not row["destination_chat_id"] else "unknown channel",
                           "family": None}
            record = {
                "job_id": row["id"], "source": row["source"], "external_id": row["external_id"],
                "title": row["title"], "company": row["company"], "posted_at": row["posted_at"],
                "scraped_at_utc": row["scraped_at"], "link": row["link"], "description": row["description"],
                "extra": {k: v for k, v in extra.items() if k not in _DROPPED_EXTRA},
                "model_input": model_input,
                "classification": result,
                "model": row["model"], "prompt_version": row["version"],
                "classified_at_utc": row["classified_at"],
                "delivery": {"channel": channel["title"], "channel_family": channel["family"],
                             "delivered_at_utc": row["notified_at"], "repost": row["reposted_at"] is not None},
                "cost": {"cached_result": not usage.get("request_id"), "request_id": usage.get("request_id"),
                         "batch_size": batch, "request_cost_usd": cost, "cost_share_usd": share},
            }
            jsonl.write(json.dumps(record, ensure_ascii=False) + "\n")
            writer.writerow({
                "job_id": row["id"], "source": row["source"], "posted_at": row["posted_at"],
                "title": row["title"], "company": row["company"], "job_family": label["job_family"],
                "job_family_label": families.get(label["job_family"], label["job_family"]),
                "specialization": label["specialization"], "employer_sector": label["employer_sector"],
                "routing_confidence": label["routing_confidence"], "needs_review": label["needs_review"],
                "seniority": (result.get("seniority") or {}).get("level"), "channel": channel["title"],
                "delivered_at": clock.to_local(row["notified_at"]) if row["notified_at"] else "",
                "repost": row["reposted_at"] is not None, "cost_share_usd": share,
                "link": row["link"], "description": row["description"]})
            stats["sources"][row["source"]] += 1
            stats["confidence"][label["routing_confidence"]] += 1
            stats["families"][label["job_family"]] += 1
            stats["review"] += bool(label["needs_review"])
            stats["cached"] += not usage.get("request_id")
            stats["cost"] += share or 0
            stats["channel_mismatch"] += channel["family"] is not None and channel["family"] != label["job_family"]
            if batch:
                stats["batches"].append(batch)

    folder = Path(MARKUP_DIR) / "enrichment"
    (output / "system_prompt.txt").write_text(enricher.prompt, encoding="utf-8")
    for name in ("schema.json", "taxonomy.json"):
        shutil.copyfile(folder / name, output / name)
    stats.update(jobs=len(rows), version=version, model=", ".join(sorted({r["model"] for r in rows})),
                 first=min((r["classified_at"] for r in rows), default=""),
                 last=max((r["classified_at"] for r in rows), default=""))
    (output / "README.md").write_text(readme(stats), encoding="utf-8")
    return stats


def readme(s: dict) -> str:
    jobs = s["jobs"] or 1
    paid = jobs - s["cached"]
    batch = statistics.median(s["batches"]) if s["batches"] else 0
    sources = ", ".join(f"{name} {count}" for name, count in s["sources"].most_common())
    confidence = ", ".join(f"{name} {s['confidence'][name]}" for name in ("High", "Medium", "Low"))
    return f"""# RTJobs classified jobs: {s['jobs']} jobs, prompt {s['version']}

Every job the live classifier labeled with prompt version `{s['version']}` (model
`{s['model']}`), classified {clock.to_local(s['first'])} to {clock.to_local(s['last'])} Cairo time.
Boards: {sources}.
Confidence: {confidence}; {s['review']} flagged needs_review.

## Files
- `jobs.jsonl`: one job per line. `model_input` is exactly the job object the model
  received; `classification` is its full answer; `delivery.channel` is the Telegram
  channel the job was posted to; `cost` is the job's share of its request.
- `jobs.csv`: the same jobs flattened for browsing (opens in Excel/Sheets).
- `system_prompt.txt`: the system message, word for word (rules + taxonomy).
- `schema.json`: the strict JSON schema the answer must match.
- `taxonomy.json`: the 26 families (25 + other), their specializations and employer sectors.

## How the model is called
One request per scrape cycle carries every new job of that cycle:
system = `system_prompt.txt`, user = `{{"jobs": [<model_input>, ...]}}`, response
format = `schema.json` (strict). Median batch: {batch:g} jobs. The system prompt is the
same every time, so the provider caches it.

## Cost baseline
${s['cost']:.2f} for {paid} paid classifications = ${s['cost'] / max(paid, 1) * 1000:.2f} per 1,000 jobs
(each request's billed cost split evenly over its jobs; failed attempts not included).
{s['cached']} jobs reused an earlier identical answer (`cost.cached_result`) at no cost.

## Read before comparing
- The labels are this model's answers, not verified truth. Agreement with it on the
  High-confidence bulk says little; the Medium/Low and needs_review jobs are where it
  was unsure, and a hand-checked sample is the only real answer key.
- `classification.job_family` decides the channel; `delivery.channel_family` is the
  channel's family ({s['channel_mismatch']} jobs differ).
- Descriptions are as posted, including recruiter contact details (the model sees
  them too). Hiring-manager names, which the model never sees, are removed. The
  data is scraped from job boards: keep it within the group, do not publish it.
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=DB_PATH)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--version", help="prompt version (default: the current prompt)")
    args = parser.parse_args()
    stats = export(args.db, args.output, args.version or Enricher().version)
    print(f"{stats['jobs']} jobs exported to {args.output}. Database unchanged.")


if __name__ == "__main__":
    main()
