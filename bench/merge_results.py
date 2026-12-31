#!/usr/bin/env python3
"""Merge per-suite bench results into results/latest.json and results/history.json."""
import json, os, datetime
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RES = os.path.join(ROOT, "results")
CT = ZoneInfo("America/Chicago")

SUITES = [
    ("telemetry", "Telemetry and APRS packet decoding", "Mon and Thu, 10:00 AM CT"),
    ("sensors", "Sensor data sanity and range checks", "Tue and Fri, 10:00 AM CT"),
    ("flight", "Flight profile, rates and burst altitude regression", "Wed and Sat, 10:00 AM CT"),
    ("thermal", "Thermal and standard atmosphere checks", "Mon and Thu, 2:00 PM CT"),
    ("integrity", "Timestamp, unit and file integrity", "Tue and Fri, 2:00 PM CT"),
    ("power", "Battery, power and radiation log checks", "Wed and Sat, 2:00 PM CT"),
    ("endpoints", "Public data endpoint, feed and schema checks", "Sun, 11:00 AM CT"),
]

def load(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default

suites_out, tests_out = [], []
for sid, name, sched in SUITES:
    d = load(os.path.join(RES, "suites", f"{sid}.json"), None)
    entry = {"id": sid, "name": name, "schedule": sched}
    if d:
        entry.update({"run_utc": d["run_utc"], "run_ct": d["run_ct"], "commit": d["commit"], "run_url": d["run_url"],
                      "total": d["total"], "passed": d["passed"], "failed": d["failed"]})
        tests_out.extend(d["tests"])
    else:
        entry.update({"total": 0, "passed": 0, "failed": 0, "run_ct": None})
    suites_out.append(entry)

now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
latest = {
    "title": "Aerostratospheric automated bench test results",
    "updated_utc": now.isoformat().replace("+00:00", "Z"),
    "updated_ct": now.astimezone(CT).strftime("%Y-%m-%d %H:%M CT"),
    "total": len(tests_out),
    "passed": sum(1 for t in tests_out if t["status"] == "pass"),
    "failed": sum(1 for t in tests_out if t["status"] != "pass"),
    "suites": suites_out,
    "tests": tests_out,
}

hist = load(os.path.join(RES, "history.json"), {"runs": []})
for sid, name, sched in SUITES:
    d = load(os.path.join(RES, "suites", f"{sid}.json"), None)
    if not d:
        continue
    key = (sid, d["run_utc"], d.get("run_url", ""))
    if any((h["suite"], h["run_utc"], h.get("run_url", "")) == key for h in hist["runs"]):
        continue
    hist["runs"].append({"suite": sid, "run_utc": d["run_utc"], "run_ct": d["run_ct"], "commit": d["commit"],
                         "run_url": d["run_url"], "total": d["total"], "passed": d["passed"], "failed": d["failed"]})
hist["runs"].sort(key=lambda h: h["run_utc"], reverse=True)
hist["runs"] = hist["runs"][:400]

os.makedirs(RES, exist_ok=True)
with open(os.path.join(RES, "latest.json"), "w", encoding="utf-8") as f:
    json.dump(latest, f, indent=2, ensure_ascii=False)
with open(os.path.join(RES, "history.json"), "w", encoding="utf-8") as f:
    json.dump(hist, f, indent=2, ensure_ascii=False)
print(f"latest: {latest['passed']}/{latest['total']} passed; history runs: {len(hist['runs'])}")
