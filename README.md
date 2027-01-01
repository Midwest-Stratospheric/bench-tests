# Aerostratospheric automated bench tests

Software bench tests for Aerostratospheric's high altitude flight systems and open data. They run on GitHub Actions on a weekly schedule, need no physical hardware, and publish real results as JSON.

Public results page: https://www.aerostratospheric.com/bench-tests.html

## Suites

| Suite | Workflow | Schedule (Central Time) |
|---|---|---|
| Telemetry and APRS packet decoding | bench-telemetry.yml | Mon and Thu, 10:00 AM CT |
| Sensor data sanity and range checks | bench-sensors.yml | Tue and Fri, 10:00 AM CT |
| Flight profile, rates and burst altitude regression | bench-flight.yml | Wed and Sat, 10:00 AM CT |
| Thermal and standard atmosphere checks | bench-thermal.yml | Mon and Thu, 2:00 PM CT |
| Timestamp, unit and file integrity | bench-integrity.yml | Tue and Fri, 2:00 PM CT |
| Battery, power and radiation log checks | bench-power.yml | Wed and Sat, 2:00 PM CT |
| Public data endpoint, feed and schema checks | bench-endpoints.yml | Sun, 11:00 AM CT |

Schedules are written in UTC for Central Standard Time. During daylight saving time each run starts one hour later in Central Time.

## Data

* `data/bloom-onboard-flight-computer-clean-2026-11-19.csv`: Project Bloom, November 19, 2026, cleaned log from our onboard flight computer system.
* `data/bloom-onboard-sounding-2026-11-19.csv`: Project Bloom sounding with phase and quality flags.
* `data/bloom-aprs-KE9CFY-11-packets-2026-11-19.csv`: recorded KE9CFY-11 APRS packets from Project Bloom.
* `data/bloom-onboard-vertical-rates-2026-11-19.csv`: derived vertical rates.
* `data/bloom-onboard-summary-2026-11-19.json` and `data/bloom-flight-summary-2026-11-19.json`: published flight summaries.
* `data/2026-09-12-x1albatross.json` and `data/2026-09-19-x2griffon.json`: earlier flight summaries from UOGW.
* `data/casey-gmc800-hourly.csv`: Casey GMC-800 hourly radiation log.

Flight and radiation data: CC BY 4.0, Aerostratospheric. UOGW dataset DOI 10.57967/hf/10335.

## Results

* `results/suites/<suite>.json`: latest run of each suite.
* `results/latest.json`: all suites merged, read by the public results page.
* `results/history.json`: one entry per run.

Run locally: `python3 bench/run_bench.py --suite all`


## Related Aerostratospheric pages

- [Automated bench test results](https://www.aerostratospheric.com/bench-tests.html)
- [Payload preparation SOP](https://www.aerostratospheric.com/sop-ops-005-payload-preparation-and-pre-flight-checks.html)
- [Standard Operating Procedures library](https://www.aerostratospheric.com/standard-operating-procedures.html)
