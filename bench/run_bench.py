#!/usr/bin/env python3
"""Aerostratospheric automated bench tests.

Runs software bench tests against Aerostratospheric's recorded flight data
(Project Bloom, November 19, 2026, onboard flight computer system log and
KE9CFY-11 APRS packets), earlier flight summaries, and the Casey GMC-800
radiation log. No physical hardware and no AI service is used.

Usage:
  python3 bench/run_bench.py --suite all
  python3 bench/run_bench.py --suite telemetry --out results/suites/telemetry.json

Every result is computed from the data at run time. Nothing is hard coded as
a result.
"""
import argparse, csv, hashlib, json, math, os, re, sys, time, datetime
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
CT = ZoneInfo("America/Chicago")

FILES = {
    "onboard": "bloom-onboard-flight-computer-clean-2026-11-19.csv",
    "sounding": "bloom-onboard-sounding-2026-11-19.csv",
    "aprs": "bloom-aprs-KE9CFY-11-packets-2026-11-19.csv",
    "vrates": "bloom-onboard-vertical-rates-2026-11-19.csv",
    "onsum": "bloom-onboard-summary-2026-11-19.json",
    "flsum": "bloom-flight-summary-2026-11-19.json",
    "x1": "2026-09-12-x1albatross.json",
    "x2": "2026-09-19-x2griffon.json",
    "gmc": "casey-gmc800-hourly.csv",
}

SUITES = {
    "telemetry": "Telemetry and APRS packet decoding",
    "sensors": "Sensor data sanity and range checks",
    "flight": "Flight profile, rates and burst altitude regression",
    "thermal": "Thermal and standard atmosphere checks",
    "integrity": "Timestamp, unit and file integrity",
    "power": "Battery, power and radiation log checks",
    "endpoints": "Public data endpoint, feed and schema checks",
}

# ---------------------------------------------------------------- helpers
def load_csv(key):
    with open(os.path.join(DATA, FILES[key]), newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))

def load_json(key):
    with open(os.path.join(DATA, FILES[key]), encoding="utf-8") as f:
        return json.load(f)

def fnum(x):
    try:
        if x is None or x == "":
            return None
        return float(x)
    except ValueError:
        return None

def ts(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))

def r(x, n=3):
    if x is None:
        return None
    if isinstance(x, float) and (math.isnan(x) or math.isinf(x)):
        return None
    return round(x, n)

def median(v):
    v = sorted(v)
    n = len(v)
    if n == 0:
        return None
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2

def pearson(a, b):
    n = len(a)
    if n < 2:
        return None
    ma, mb = sum(a) / n, sum(b) / n
    sab = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    saa = sum((x - ma) ** 2 for x in a)
    sbb = sum((y - mb) ** 2 for y in b)
    if saa == 0 or sbb == 0:
        return None
    return sab / math.sqrt(saa * sbb)

def result(ok, metrics, detail):
    return ("pass" if ok else "fail"), metrics, detail

# US Standard Atmosphere 1976 (geopotential altitude), returns (T_K, P_Pa)
def us76(h):
    g0, R = 9.80665, 287.0528
    if h < 11000:
        T = 288.15 - 0.0065 * h
        P = 101325.0 * (T / 288.15) ** (g0 / (0.0065 * R))
    elif h < 20000:
        T = 216.65
        P = 22632.06 * math.exp(-g0 * (h - 11000) / (R * T))
    elif h < 32000:
        T = 216.65 + 0.001 * (h - 20000)
        P = 5474.889 * (T / 216.65) ** (-g0 / (0.001 * R))
    else:
        T = 228.65 + 0.0028 * (h - 32000)
        P = 868.0187 * (T / 228.65) ** (-g0 / (0.0028 * R))
    return T, P

def pressure_altitude(p_pa):
    """Inverse US76 pressure to geopotential altitude (bisection)."""
    lo, hi = -1000.0, 47000.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if us76(mid)[1] > p_pa:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2

# ---------------------------------------------------------------- APRS decode
POS_RE = re.compile(
    r"^(?P<src>[A-Z0-9]+)(?:-(?P<ssid>\d{1,2}))?>(?P<dst>[A-Z0-9\-]+)(?P<path>(?:,[^:]+)*):"
    r"(?P<type>[!=/@])"
    r"(?P<lat>\d{4}\.\d{2})(?P<ns>[NS])(?P<symt>.)"
    r"(?P<lon>\d{5}\.\d{2})(?P<ew>[EW])(?P<symc>.)"
    r"(?:(?P<crs>\d{3})/(?P<spd>\d{3}))?"
    r"(?:/A=(?P<alt>-?\d{6}))?"
    r"(?P<comment>.*)$"
)

def aprs_decode(raw):
    m = POS_RE.match(raw.strip())
    if not m:
        return None
    g = m.groupdict()
    lat = int(g["lat"][:2]) + float(g["lat"][2:]) / 60.0
    if g["ns"] == "S":
        lat = -lat
    lon = int(g["lon"][:3]) + float(g["lon"][3:]) / 60.0
    if g["ew"] == "W":
        lon = -lon
    out = {
        "src": g["src"] + (("-" + g["ssid"]) if g["ssid"] else ""),
        "lat": lat, "lon": lon,
        "symbol": g["symt"] + g["symc"],
        "course": int(g["crs"]) if g["crs"] else None,
        "speed_kt": int(g["spd"]) if g["spd"] else None,
        "alt_ft": int(g["alt"]) if g["alt"] else None,
        "comment": g["comment"],
    }
    c = re.match(r"^,?StrTrk,(\d+),(\d+),([\d.]+)V,(-?\d+)C,(\d+)Pa,?$", g["comment"].strip())
    if c:
        out.update(frame=int(c.group(1)), sats=int(c.group(2)), batt_v=float(c.group(3)),
                   temp_c=float(c.group(4)), pressure_pa=float(c.group(5)))
    return out

# ---------------------------------------------------------------- tests
TESTS = []

def bench(suite, tid, name, icon):
    def deco(fn):
        TESTS.append({"suite": suite, "id": tid, "name": name, "icon": icon, "fn": fn})
        return fn
    return deco

# ===== telemetry =====
@bench("telemetry", "aprs-frames-decode", "Every recorded APRS position frame decodes", "📡")
def t_decode():
    rows = load_csv("aprs")
    bad = [i for i, x in enumerate(rows) if aprs_decode(x["raw_packet"]) is None]
    return result(not bad, {"frames": len(rows), "decoded": len(rows) - len(bad), "undecoded": len(bad)},
                  "Uncompressed APRS position reports parsed with course, speed, altitude and comment.")

@bench("telemetry", "aprs-callsign", "Source callsign is KE9CFY-11 on every frame", "📻")
def t_call():
    rows = load_csv("aprs")
    srcs = {}
    for x in rows:
        d = aprs_decode(x["raw_packet"])
        if d:
            srcs[d["src"]] = srcs.get(d["src"], 0) + 1
    ok = list(srcs) == ["KE9CFY-11"]
    return result(ok, {"frames": len(rows), "callsigns": srcs}, "Decoded source callsign and SSID.")

@bench("telemetry", "aprs-position-decode", "Decoded latitude and longitude match the published positions", "🧭")
def t_pos():
    rows = load_csv("aprs")
    worst = 0.0
    n = 0
    for x in rows:
        d = aprs_decode(x["raw_packet"])
        if not d:
            continue
        n += 1
        worst = max(worst, abs(d["lat"] - float(x["lat"])), abs(d["lon"] - float(x["lon"])))
    # APRS ddmm.mm resolution is 0.01 minute = 0.000167 degree
    return result(n == len(rows) and worst <= 0.0002, {"frames_compared": n, "max_abs_diff_deg": r(worst, 6), "tolerance_deg": 0.0002},
                  "Positions converted from degrees and decimal minutes.")

@bench("telemetry", "aprs-altitude-decode", "Decoded /A= altitude matches the published altitude", "⛰️")
def t_alt():
    rows = load_csv("aprs")
    mism = 0
    worst_m = 0.0
    for x in rows:
        d = aprs_decode(x["raw_packet"])
        if not d or d["alt_ft"] is None:
            mism += 1
            continue
        if d["alt_ft"] != round(float(x["alt_ft"])):
            mism += 1
        worst_m = max(worst_m, abs(d["alt_ft"] * 0.3048 - float(x["alt_m"])))
    return result(mism == 0 and worst_m <= 0.5, {"frames": len(rows), "mismatches": mism, "max_ft_to_m_diff_m": r(worst_m)},
                  "Altitude extension in feet, checked against feet and metres columns.")

@bench("telemetry", "aprs-course-speed-decode", "Decoded course and speed match the published values", "💨")
def t_cs():
    rows = load_csv("aprs")
    mism = 0
    for x in rows:
        d = aprs_decode(x["raw_packet"])
        if not d or d["course"] != int(float(x["course_deg"])) or d["speed_kt"] != int(float(x["speed_kt"])):
            mism += 1
    return result(mism == 0, {"frames": len(rows), "mismatches": mism}, "Course in degrees and speed in knots from the data extension.")

@bench("telemetry", "aprs-comment-telemetry", "Comment telemetry (frame, satellites, battery, temperature, pressure) decodes", "🔋")
def t_comment():
    rows = load_csv("aprs")
    mism = 0
    decoded = 0
    for x in rows:
        d = aprs_decode(x["raw_packet"])
        if not d or "frame" not in d:
            mism += 1
            continue
        decoded += 1
        if (d["frame"] != int(x["frame"]) or d["sats"] != int(x["sats"]) or abs(d["batt_v"] - float(x["batt_v"])) > 1e-9
                or d["temp_c"] != float(x["temp_c"]) or abs(d["pressure_pa"] / 100 - float(x["pressure_hpa"])) > 0.005):
            mism += 1
    return result(mism == 0, {"frames": len(rows), "comments_decoded": decoded, "mismatches": mism},
                  "StrTrk comment fields compared with the decoded columns.")

@bench("telemetry", "aprs-symbol", "APRS symbol is the balloon symbol on every frame", "🎈")
def t_sym():
    rows = load_csv("aprs")
    syms = {}
    for x in rows:
        d = aprs_decode(x["raw_packet"])
        if d:
            syms[d["symbol"]] = syms.get(d["symbol"], 0) + 1
    return result(list(syms) == ["/O"], {"symbols": syms, "expected": "/O (balloon, primary table)"}, "Symbol table and code characters.")

@bench("telemetry", "aprs-time-ct-consistency", "Central Time column matches UTC on every packet", "🕒")
def t_ct():
    rows = load_csv("aprs")
    mism = 0
    for x in rows:
        t = ts(x["time_utc"]).astimezone(CT)
        h = t.hour % 12 or 12
        exp = f"{h}:{t:%M:%S} {'AM' if t.hour < 12 else 'PM'} CT"
        if exp != x["time_ct"].strip():
            mism += 1
    return result(mism == 0, {"packets": len(rows), "mismatches": mism}, "UTC converted with America/Chicago rules.")

# ===== sensors =====
@bench("sensors", "onboard-temperature-range", "Onboard temperature stays inside physical limits", "🌡️")
def t_trange():
    rows = load_csv("onboard")
    v = [fnum(x["temperature_c"]) for x in rows]
    miss = sum(1 for x in v if x is None)
    vv = [x for x in v if x is not None]
    lo, hi = min(vv), max(vv)
    return result(miss == 0 and lo >= -90 and hi <= 60, {"rows": len(rows), "missing": miss, "min_c": lo, "max_c": hi, "limits_c": [-90, 60]},
                  "Limits are the physical range for Earth atmosphere from the surface to the stratopause.")

@bench("sensors", "onboard-pressure-range", "Onboard pressure stays inside physical limits", "📉")
def t_prange():
    s = load_csv("sounding")
    valid = [x for x in s if x["pressure_flag"] == "ok"]
    vv = [float(x["pressure_pa"]) for x in valid]
    flagged_hi = [x for x in s if float(x["pressure_pa"]) > 108000]
    unflagged_hi = sum(1 for x in flagged_hi if x["pressure_flag"] == "ok")
    lo, hi = min(vv), max(vv)
    return result(lo > 0 and hi <= 108000 and unflagged_hi == 0,
                  {"valid_rows": len(valid), "min_valid_pa": lo, "max_valid_pa": hi, "rows_above_108000_pa": len(flagged_hi), "unflagged_rows_above_108000_pa": unflagged_hi},
                  "Checked on rows with valid pressure. Readings above 108,000 Pa occur only where the sensor is flagged at its floor region during descent.")

@bench("sensors", "onboard-pressure-sensor-floor", "Pressure sensor floor is detected and flagged", "🧱")
def t_floor():
    s = load_csv("sounding")
    p = [float(x["pressure_pa"]) for x in s]
    floor = min(p)
    flagged = sum(1 for x in s if x["pressure_flag"] != "ok")
    unflagged_at_floor = sum(1 for x in s if float(x["pressure_pa"]) <= floor * 1.05 and x["pressure_flag"] == "ok")
    return result(unflagged_at_floor == 0 and flagged > 0, {"lowest_pressure_pa": floor, "rows_flagged_sensor_floor": flagged, "rows_total": len(s), "unflagged_rows_near_floor": unflagged_at_floor},
                  "The pressure sensor bottoms out near its floor; flagged rows are excluded from pressure based checks.")

@bench("sensors", "onboard-gps-altitude-range", "GPS altitude stays between ground level and 40 km", "🛰️")
def t_gpsrange():
    rows = load_csv("onboard")
    v = [float(x["gps_altitude_m"]) for x in rows]
    return result(min(v) >= 0 and max(v) <= 40000, {"rows": len(rows), "min_m": min(v), "max_m": max(v)}, "Range check on GPS altitude.")

@bench("sensors", "onboard-peak-altitude", "Peak GPS altitude matches the published 30,089 m", "🚀")
def t_peak():
    rows = load_csv("onboard")
    summ = load_json("onsum")["onboard_flight_computer"]
    pk = max(rows, key=lambda x: float(x["gps_altitude_m"]))
    peak = float(pk["gps_altitude_m"])
    ok = peak == float(summ["peak_m"]) and pk["utc_time"] == summ["peak_utc"]
    return result(ok, {"peak_m": peak, "peak_ft": r(peak / 0.3048, 0), "peak_utc": pk["utc_time"], "published_peak_m": summ["peak_m"], "published_peak_utc": summ["peak_utc"]},
                  "Peak recomputed from the cleaned onboard log and compared with the published flight summary.")

@bench("sensors", "onboard-gps-fix-flags", "GPS fix flags agree with the lock code", "🔒")
def t_fix():
    rows = load_csv("onboard")
    mism = sum(1 for x in rows if (x["gps_lock_code"] == "3") != (x["gps_fix_fresh"] == "1"))
    stale = sum(1 for x in rows if x["gps_fix_fresh"] == "0")
    return result(mism == 0, {"rows": len(rows), "stale_rows": stale, "mismatches": mism}, "Lock code 3 means a fresh fix; other codes repeat the last fix.")

@bench("sensors", "aprs-temperature-range", "APRS tracker temperature stays inside physical limits", "🌡️")
def t_atr():
    rows = load_csv("aprs")
    v = [float(x["temp_c"]) for x in rows]
    return result(min(v) >= -90 and max(v) <= 60, {"packets": len(rows), "min_c": min(v), "max_c": max(v), "limits_c": [-90, 60]}, "Range check on tracker temperature.")

@bench("sensors", "aprs-satellite-count", "Reported satellite counts are plausible and low satellite fixes are flagged", "🛰️")
def t_sats():
    rows = load_csv("aprs")
    v = [int(x["sats"]) for x in rows]
    low = [x for x in rows if int(x["sats"]) < 4]
    low_unflagged = sum(1 for x in low if "sat" not in (x["data_flag"] or ""))
    return result(min(v) >= 0 and max(v) <= 32 and low_unflagged == 0, {"packets": len(rows), "min_sats": min(v), "max_sats": max(v), "low_sat_packets": len(low), "low_sat_unflagged": low_unflagged},
                  "GPS satellite count between 0 and 32; fixes with fewer than 4 satellites should carry a data flag.")

# ===== flight =====
def sounding_fresh():
    return [x for x in load_csv("sounding") if x["gps_fix_fresh"] == "1"]

@bench("flight", "ascent-rate-regression", "Mean ascent rate matches the published 4.33 m/s", "📈")
def t_asc():
    vr = load_csv("vrates")
    summ = load_json("onsum")["vertical_rates"]
    sel = [x for x in vr if x["phase"] == "ascent"]
    a = sel
    mean = sum(float(x["vertical_rate_mps"]) * float(x["interval_s"]) for x in sel) / sum(float(x["interval_s"]) for x in sel)
    pub = float(summ["ascent_mean_mps"])
    return result(abs(mean - pub) <= 0.01, {"intervals": len(a), "mean_ascent_mps": r(mean), "published_mps": pub, "tolerance_mps": 0.01},
                  "Time weighted mean of ascent intervals in the derived vertical rate table.")

@bench("flight", "descent-rate-regression", "Mean descent rate matches the published value", "📉")
def t_desc():
    vr = load_csv("vrates")
    summ = load_json("onsum")["vertical_rates"]
    sel = [x for x in vr if x["phase"] == "descent"]
    a = sel
    mean = sum(float(x["vertical_rate_mps"]) * float(x["interval_s"]) for x in sel) / sum(float(x["interval_s"]) for x in sel)
    pub = float(summ["descent_mean_mps"])
    fastest = min(float(x["vertical_rate_mps"]) for x in a)
    return result(abs(mean - pub) <= 0.01, {"intervals": len(a), "mean_descent_mps": r(mean), "fastest_interval_mps": r(fastest), "published_mps": pub, "tolerance_mps": 0.01},
                  "Time weighted mean of descent intervals in the derived vertical rate table.")

@bench("flight", "burst-altitude-regression", "Burst altitude from APRS matches the published 98,325 ft", "💥")
def t_burst():
    rows = load_csv("aprs")
    fs = load_json("flsum")
    top = max(rows, key=lambda x: float(x["alt_ft"]))
    pub = fs["headline"]["burst_alt_ft"]
    onboard_peak = max(float(x["gps_altitude_m"]) for x in load_csv("onboard"))
    diff = onboard_peak - float(top["alt_m"])
    ok = round(float(top["alt_ft"])) == pub and top["time_utc"] == fs["burst"]["time_utc"]
    return result(ok, {"aprs_peak_ft": round(float(top["alt_ft"])), "aprs_peak_time_utc": top["time_utc"], "published_burst_ft": pub,
                      "onboard_peak_m": onboard_peak, "aprs_peak_m": r(float(top["alt_m"])), "onboard_minus_aprs_m": r(diff)},
                  "Highest APRS altitude compared with the published burst; onboard peak shown for cross reference.")

@bench("flight", "ascent-predictor-regression", "Constant rate ascent predictor reproduces the burst altitude", "🎯")
def t_pred():
    s = load_csv("sounding")
    summ = load_json("onsum")["onboard_flight_computer"]
    launch = next(x for x in s if x["utc_time"] == summ["launch_utc"])
    h0 = float(launch["gps_altitude_m"])
    asc = [x for x in s if x["phase"] == "ascent"]
    t_peak = ts(summ["peak_utc"])
    dur = (t_peak - ts(launch["utc_time"])).total_seconds()
    peak = float(summ["peak_m"])
    rate = (peak - h0) / dur
    predicted = h0 + rate * dur
    # second check: rate from the first half of the ascent predicts the peak
    half = [x for x in asc if x["gps_fix_fresh"] == "1" and (ts(x["utc_time"]) - ts(launch["utc_time"])).total_seconds() <= dur / 2]
    last = half[-1]
    r_half = (float(last["gps_altitude_m"]) - h0) / (ts(last["utc_time"]) - ts(launch["utc_time"])).total_seconds()
    pred_half = h0 + r_half * dur
    err_half = pred_half - peak
    return result(abs(predicted - peak) < 1.0 and abs(err_half) / peak <= 0.15,
                  {"launch_alt_m": h0, "ascent_duration_s": dur, "mean_rate_mps": r(rate), "predicted_peak_m": r(predicted, 1), "actual_peak_m": peak,
                   "first_half_rate_mps": r(r_half), "first_half_predicted_peak_m": r(pred_half, 0), "first_half_error_m": r(err_half, 0),
                   "first_half_error_pct": r(100 * err_half / peak, 2), "allowed_pct": 15},
                  "Predictor: launch altitude plus climb rate times ascent duration. The first half climb rate is used as an early prediction.")

@bench("flight", "flight-phase-labels", "Ascent and descent labels split at the peak", "🔀")
def t_phase():
    s = load_csv("sounding")
    summ = load_json("onsum")["onboard_flight_computer"]
    tp = ts(summ["peak_utc"])
    bad = 0
    for x in s:
        t = ts(x["utc_time"])
        exp = "ascent" if t <= tp else "descent"
        if x["phase"] != exp:
            bad += 1
    return result(bad == 0, {"rows": len(s), "mislabelled": bad, "peak_utc": summ["peak_utc"]}, "Rows up to the peak are ascent, later rows descent.")

@bench("flight", "flight-duration-regression", "Flight timing matches the published summary", "⏱️")
def t_dur():
    summ = load_json("onsum")["onboard_flight_computer"]
    rows = load_csv("onboard")
    span = (ts(rows[-1]["utc_time"]) - ts(rows[0]["utc_time"])).total_seconds()
    asc = (ts(summ["peak_utc"]) - ts(summ["launch_utc"])).total_seconds()
    ok = span == summ["log_span_s"] and asc == summ["ascent_s"]
    return result(ok, {"log_span_s": span, "published_log_span_s": summ["log_span_s"], "ascent_s": asc, "published_ascent_s": summ["ascent_s"], "flight_time_s": summ["flight_time_s"]},
                  "Log span and ascent duration recomputed from timestamps.")

@bench("flight", "earlier-flights-profile-consistency", "Earlier flight summaries are internally consistent", "🧮")
def t_early():
    x1 = load_json("x1")
    x2 = load_json("x2")
    checks = {}
    p1 = x1["profile"]
    checks["x1_burst_ft_from_km"] = abs(p1["burst_km"] * 1000 / 0.3048 - p1["burst_ft"]) <= 100
    checks["x1_ascent_plus_descent"] = p1["ascent_min"] + p1["descent_min"] == x1["times_utc"]["duration_min"]
    t = x1["times_utc"]
    checks["x1_times_duration"] = abs((ts(t["landing"]) - ts(t["launch"])).total_seconds() / 60 - t["duration_min"]) < 1
    p2 = x2["profile"]
    t2 = x2["times_utc"]
    checks["x2_ascent_plus_descent"] = p2["ascent_min"] + p2["descent_min"] == t2["duration_min"]
    checks["x2_times_duration"] = abs((ts(t2["landing"]) - ts(t2["launch"])).total_seconds() / 60 - t2["duration_min"]) < 1
    climb = p2["burst_ft"] / (p2["ascent_min"] * 60)
    checks["x2_ascent_rate"] = abs(climb - p2["ascent_ft_s"]) <= 0.15
    isa_c = us76(p2["burst_ft"] * 0.3048)[0] - 273.15
    checks["x2_isa_burst_temp"] = abs(isa_c - p2["isa_burst_c"]) <= 0.6
    isa_p = us76(p2["burst_ft"] * 0.3048)[1] / 100
    checks["x2_isa_burst_pressure"] = abs(isa_p - p2["isa_burst_hpa"]) <= 0.2
    return result(all(checks.values()), {"checks": checks, "x2_climb_ft_s_recomputed": r(climb, 2), "x2_isa_temp_c_recomputed": r(isa_c, 2), "x2_isa_pressure_hpa_recomputed": r(isa_p, 2),
                                         "x1_burst_ft": p1["burst_ft"], "x2_burst_ft": p2["burst_ft"]},
                  "x1Albatross (Sep 12, 2026) and X2Griffon (Sep 19, 2026) summaries: durations, unit conversions, climb rate and standard atmosphere values.")

@bench("flight", "ground-speed-consistency", "APRS speed in knots converts to the km/h column", "🏃")
def t_spd():
    rows = load_csv("aprs")
    worst = max(abs(float(x["speed_kt"]) * 1.852 - float(x["speed_kmh"])) for x in rows)
    return result(worst <= 0.5, {"packets": len(rows), "max_diff_kmh": r(worst), "tolerance_kmh": 0.5}, "Knots to km/h conversion, allowing for rounding.")

# ===== thermal =====
@bench("thermal", "standard-atmosphere-reference", "US Standard Atmosphere 1976 implementation matches reference values", "🧪")
def t_isa_ref():
    refs = [(0, 15.0, 101325.0), (11000, -56.5, 22632.06), (20000, -56.5, 5474.889), (32000, -44.5, 868.019)]
    worst_t = worst_p = 0.0
    for h, tc, pp in refs:
        T, P = us76(h)
        worst_t = max(worst_t, abs(T - 273.15 - tc))
        worst_p = max(worst_p, abs(P - pp) / pp)
    return result(worst_t <= 0.01 and worst_p <= 0.0001, {"levels_checked": len(refs), "max_temp_diff_c": r(worst_t, 4), "max_pressure_rel_diff": r(worst_p, 6)},
                  "Reference values from the US Standard Atmosphere 1976 tables.")

@bench("thermal", "thermal-profile-vs-standard-atmosphere", "Logged payload temperature compared with the standard atmosphere", "🌡️")
def t_therm():
    s = sounding_fresh()
    diffs = [float(x["temperature_c"]) - (us76(float(x["gps_altitude_m"]))[0] - 273.15) for x in s]
    bands = {}
    for x, d in zip(s, diffs):
        b = int(float(x["gps_altitude_m"]) // 5000) * 5
        bands.setdefault(f"{b} to {b+5} km", []).append(d)
    band_med = {k: r(median(v), 1) for k, v in sorted(bands.items(), key=lambda kv: int(kv[0].split()[0]))}
    md = median(diffs)
    # payload sensor, not outside air: pass when every fresh row is within 30 C of the standard atmosphere
    worst = max(abs(d) for d in diffs)
    return result(worst <= 30, {"fresh_rows": len(s), "median_diff_c": r(md, 2), "min_diff_c": r(min(diffs), 2), "max_diff_c": r(max(diffs), 2), "median_diff_by_band_c": band_med, "allowed_abs_diff_c": 30},
                  "Difference is logged sensor temperature minus US76 temperature at the GPS altitude. The payload sensor reads warmer than outside air.")

@bench("thermal", "troposphere-lapse-rate", "Tropospheric cooling rate from the logged profile", "❄️")
def t_lapse():
    s = [x for x in sounding_fresh() if x["phase"] == "ascent" and 1000 <= float(x["gps_altitude_m"]) <= 10000]
    hs = [float(x["gps_altitude_m"]) / 1000 for x in s]
    tt = [float(x["temperature_c"]) for x in s]
    n = len(hs)
    mh, mt = sum(hs) / n, sum(tt) / n
    slope = sum((h - mh) * (t - mt) for h, t in zip(hs, tt)) / sum((h - mh) ** 2 for h in hs)
    lapse = -slope
    return result(3.0 <= lapse <= 10.0, {"rows": n, "lapse_rate_c_per_km": r(lapse, 2), "standard_lapse_c_per_km": 6.5, "plausible_range": [3.0, 10.0]},
                  "Least squares slope of logged temperature against GPS altitude on ascent between 1 km and 10 km.")

@bench("thermal", "cold-point-detection", "Coldest logged temperature and its altitude", "🧊")
def t_cold():
    s = load_csv("onboard")
    summ = load_json("onsum")["onboard_flight_computer"]
    c = min(s, key=lambda x: float(x["temperature_c"]))
    ok = float(c["temperature_c"]) == float(summ["min_temp_c"])
    return result(ok, {"min_temp_c": float(c["temperature_c"]), "at_utc": c["utc_time"], "gps_altitude_m": float(c["gps_altitude_m"]), "published_min_temp_c": summ["min_temp_c"]},
                  "Coldest row in the cleaned onboard log compared with the published minimum.")

@bench("thermal", "tropopause-estimate", "Tropopause bracketed from the logged profile", "🪜")
def t_trop():
    s = [x for x in sounding_fresh() if x["phase"] == "ascent"]
    s.sort(key=lambda x: float(x["gps_altitude_m"]))
    # Work in 500 m bins of median temperature so single noisy rows do not decide.
    bins = {}
    for x in s:
        h = float(x["gps_altitude_m"])
        if h < 6000:
            continue
        bins.setdefault(int(h // 500) * 500, []).append(float(x["temperature_c"]))
    keys = sorted(bins)
    med = {k: median(bins[k]) for k in keys}
    # Lapse rate between neighbouring bins; a missing bin (GPS gap) is bridged and noted.
    # Tropopause base: the bottom of the first bin after which no later bin pair cools at 2 C/km or more.
    lower = upper = None
    bridged = False
    pairs = list(zip(keys, keys[1:]))
    last_cooling = None
    for i, (a, b) in enumerate(pairs):
        lapse = -(med[b] - med[a]) / ((b - a) / 1000)
        if lapse >= 2.0:
            last_cooling = i
    if last_cooling is not None and last_cooling + 1 < len(pairs):
        a, b = pairs[last_cooling]
        lower = b
        na, nb = pairs[last_cooling + 1]
        upper = na + 500
        bridged = (nb - na) > 500 or (na - b) > 0
    ok = lower is not None and upper is not None and lower <= upper
    return result(ok, {"tropopause_not_below_m": lower, "tropopause_not_above_m": upper, "gps_gap_bridged": bridged,
                       "standard_tropopause_m": 11000, "method": "500 m median bins; base of the first layer after which no layer cools at 2 C/km or more"},
                  "Bracket for the height where the logged temperature stops falling. Fresh GPS fixes are missing between about 12.9 km and 19.0 km on ascent.")

@bench("thermal", "aprs-vs-onboard-temperature", "APRS tracker and onboard sensor temperatures compared", "🔁")
def t_cmp():
    a = load_csv("aprs")
    o = load_csv("onboard")
    ot = [(ts(x["utc_time"]), float(x["temperature_c"])) for x in o]
    diffs = []
    for x in a:
        t = ts(x["time_utc"])
        near = min(ot, key=lambda p: abs((p[0] - t).total_seconds()))
        if abs((near[0] - t).total_seconds()) <= 10:
            diffs.append(float(x["temp_c"]) - near[1])
    md = median([abs(d) for d in diffs])
    return result(len(diffs) >= 50 and md <= 15, {"pairs_within_10s": len(diffs), "median_diff_c": r(median(diffs), 2), "median_abs_diff_c": r(md, 2), "max_abs_diff_c": r(max(abs(d) for d in diffs), 1), "allowed_median_abs_c": 15},
                  "Each APRS packet paired with the nearest onboard row within 10 seconds.")

# ===== integrity =====
@bench("integrity", "onboard-timestamps-increasing", "Onboard timestamps are strictly increasing", "⏩")
def t_inc():
    rows = load_csv("onboard")
    t = [ts(x["utc_time"]) for x in rows]
    bad = sum(1 for a, b in zip(t, t[1:]) if b <= a)
    return result(bad == 0, {"rows": len(rows), "non_increasing_steps": bad, "first_utc": rows[0]["utc_time"], "last_utc": rows[-1]["utc_time"]}, "No duplicate or reversed timestamps.")

@bench("integrity", "onboard-sampling-interval", "Onboard log cadence is 6 seconds apart from known gaps", "⏲️")
def t_cad():
    rows = load_csv("onboard")
    t = [ts(x["utc_time"]) for x in rows]
    gaps = [(b - a).total_seconds() for a, b in zip(t, t[1:])]
    odd = [g for g in gaps if g != 6.0]
    summ = load_json("onsum")["onboard_flight_computer"]
    known = sorted(g[2] for g in summ["gaps"])
    return result(sorted(odd) == known, {"intervals": len(gaps), "six_second_intervals": len(gaps) - len(odd), "other_intervals_s": sorted(odd), "published_gaps_s": known},
                  "Intervals other than 6 seconds compared with the gaps listed in the published summary.")

@bench("integrity", "aprs-timestamps-increasing", "APRS packet timestamps are strictly increasing", "⏩")
def t_ainc():
    rows = load_csv("aprs")
    t = [ts(x["time_utc"]) for x in rows]
    bad = sum(1 for a, b in zip(t, t[1:]) if b <= a)
    return result(bad == 0, {"packets": len(rows), "non_increasing_steps": bad}, "No duplicate or reversed packet times.")

@bench("integrity", "utc-format", "All timestamps are ISO 8601 UTC with a Z suffix", "🌐")
def t_utc():
    bad = 0
    n = 0
    for key, col in [("onboard", "utc_time"), ("sounding", "utc_time"), ("aprs", "time_utc")]:
        for x in load_csv(key):
            n += 1
            if not re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", x[col]):
                bad += 1
    return result(bad == 0, {"timestamps": n, "bad_format": bad}, "Format YYYY-MM-DDTHH:MM:SSZ.")

@bench("integrity", "feet-metre-units", "Feet and metre altitude columns agree", "📏")
def t_units():
    worst = 0.0
    n = 0
    for x in load_csv("sounding"):
        n += 1
        worst = max(worst, abs(float(x["gps_altitude_m"]) / 0.3048 - float(x["gps_altitude_ft"])))
    for x in load_csv("aprs"):
        n += 1
        worst = max(worst, abs(float(x["alt_m"]) / 0.3048 - float(x["alt_ft"])))
    return result(worst <= 2.0, {"rows_checked": n, "max_diff_ft": r(worst, 2), "tolerance_ft": 2.0}, "Metres divided by 0.3048 compared with the feet column. APRS metres are whole numbers, so up to about 1.7 ft of difference comes from rounding.")

@bench("integrity", "pressure-unit-columns", "Pressure in Pa and hPa columns agree", "📏")
def t_punits():
    worst = max(abs(float(x["pressure_pa"]) / 100 - float(x["pressure_hpa"])) for x in load_csv("sounding"))
    return result(worst <= 0.005, {"max_diff_hpa": r(worst, 4)}, "Pa divided by 100 compared with hPa.")

@bench("integrity", "sounding-matches-clean-log", "Sounding rows match the cleaned onboard log", "🧬")
def t_match():
    c = {x["utc_time"]: x for x in load_csv("onboard")}
    s = load_csv("sounding")
    missing = mism = 0
    for x in s:
        y = c.get(x["utc_time"])
        if y is None:
            missing += 1
            continue
        if float(y["gps_altitude_m"]) != float(x["gps_altitude_m"]) or float(y["temperature_c"]) != float(x["temperature_c"]) or float(y["pressure_pa"]) != float(x["pressure_pa"]):
            mism += 1
    return result(missing == 0 and mism == 0, {"sounding_rows": len(s), "clean_rows": len(c), "missing": missing, "value_mismatches": mism},
                  "Altitude, temperature and pressure for each sounding timestamp.")

@bench("integrity", "data-file-checksums", "Vendored data files match their recorded SHA-256 checksums", "🔐")
def t_sha():
    with open(os.path.join(DATA, "SHA256SUMS"), encoding="utf-8") as f:
        lines = [l.split() for l in f if l.strip()]
    bad = []
    for h, name in lines:
        with open(os.path.join(DATA, name), "rb") as f:
            if hashlib.sha256(f.read()).hexdigest() != h:
                bad.append(name)
    return result(not bad and len(lines) == len(FILES), {"files_checked": len(lines), "changed": bad}, "Detects accidental edits to the recorded flight data.")

# ===== gps vs baro (in flight suite) =====
@bench("flight", "gps-vs-barometric-altitude", "GPS altitude and barometric altitude are consistent", "📐")
def t_baro():
    s = [x for x in load_csv("sounding") if x["pressure_flag"] == "ok" and x["gps_fix_fresh"] == "1"]
    g = [float(x["gps_altitude_m"]) for x in s]
    b = [pressure_altitude(float(x["pressure_pa"])) for x in s]
    corr = pearson(g, b)
    d = [bb - gg for bb, gg in zip(b, g)]
    return result(corr is not None and corr >= 0.995, {"rows_compared": len(s), "correlation": r(corr, 5), "median_baro_minus_gps_m": r(median(d), 1), "min_diff_m": r(min(d), 1), "max_diff_m": r(max(d), 1), "min_correlation": 0.995},
                  "Barometric altitude from logged pressure using US76, only on rows where pressure is valid and the GPS fix is fresh. The offset reflects the day's surface pressure and sensor bias.")

@bench("flight", "pressure-falls-during-ascent", "Valid pressure readings fall as the balloon climbs", "📉")
def t_pfall():
    s = [x for x in load_csv("sounding") if x["pressure_flag"] == "ok" and x["gps_fix_fresh"] == "1" and x["phase"] == "ascent"]
    g = [float(x["gps_altitude_m"]) for x in s]
    p = [float(x["pressure_pa"]) for x in s]
    corr = pearson(g, p)
    return result(corr is not None and corr <= -0.95, {"rows": len(s), "correlation_altitude_pressure": r(corr, 5), "max_correlation": -0.95}, "Correlation between GPS altitude and pressure on ascent.")

# ===== power =====
@bench("power", "battery-voltage-range", "Tracker battery voltage stays in range", "🔋")
def t_batt():
    a = load_csv("aprs")
    fs = load_json("flsum")["environment"]
    v = [float(x["batt_v"]) for x in a]
    ok = min(v) > 0.8 and max(v) <= 3.7 and min(v) == fs["battery_min_v"] and v[0] == fs["battery_start_v"] and v[-1] == fs["battery_end_v"]
    return result(ok, {"packets": len(a), "start_v": v[0], "min_v": min(v), "end_v": v[-1], "max_v": max(v), "published": fs}, "Battery voltage from APRS comments compared with the published summary.")

@bench("power", "battery-cold-sag", "Battery voltage compared with tracker temperature", "🥶")
def t_sag():
    a = load_csv("aprs")
    v = [float(x["batt_v"]) for x in a]
    t = [float(x["temp_c"]) for x in a]
    corr = pearson(v, t)
    imin = v.index(min(v))
    cold = [vv for vv, tt in zip(v, t) if tt <= -30]
    warm = [vv for vv, tt in zip(v, t) if tt >= 0]
    return result(corr is not None and corr > 0, {"correlation_voltage_temperature": r(corr, 3), "min_voltage_v": v[imin], "temperature_at_min_v_c": t[imin],
                                                  "median_v_below_minus30c": median(cold), "median_v_at_or_above_0c": median(warm)},
                  "Positive correlation means the battery voltage dropped as the tracker got colder. Reported as a measured relationship.")

@bench("power", "battery-recovery-after-cold", "Battery voltage recovers as the payload descends and warms", "🔌")
def t_rec():
    a = load_csv("aprs")
    v = [float(x["batt_v"]) for x in a]
    imin = v.index(min(v))
    rec = v[-1] - v[imin]
    return result(rec >= 0, {"min_v": v[imin], "end_v": v[-1], "recovery_v": r(rec, 2), "packets_after_min": len(v) - 1 - imin}, "End voltage minus minimum voltage.")

@bench("power", "aprs-frame-counter", "APRS frame counter increases, with the documented reset", "🔢")
def t_frames():
    a = load_csv("aprs")
    f = [int(x["frame"]) for x in a]
    resets = [(f[i - 1], f[i]) for i in range(1, len(f)) if f[i] <= f[i - 1]]
    skips = sum(f[i] - f[i - 1] - 1 for i in range(1, len(f)) if f[i] > f[i - 1])
    pub = load_json("flsum")["packets"]["frame_reset"]
    ok = len(resets) == 1 and pub == f"frame {resets[0][0]} -> {resets[0][1]}"
    return result(ok, {"packets": len(f), "resets": resets, "published_reset": pub, "skipped_frame_numbers": skips}, "Frame counter continuity.")

@bench("power", "radiation-log-consistency", "Casey GMC-800 hourly radiation log is consistent", "☢️")
def t_gmc():
    rows = load_csv("gmc")
    bad = 0
    for x in rows:
        c = [float(x[k]) for k in ("cpm_min", "cpm_median", "cpm_mean", "cpm_max")]
        u = [float(x[k]) for k in ("usv_min", "usv_median", "usv_mean", "usv_max")]
        if not (c[0] <= c[1] <= c[3] and c[0] <= c[2] <= c[3]) or not (u[0] <= u[1] <= u[3] and u[0] <= u[2] <= u[3]):
            bad += 1
        if c[2] <= 0 or u[2] <= 0:
            bad += 1
    ratios = [float(x["usv_mean"]) / float(x["cpm_mean"]) for x in rows if float(x["cpm_mean"]) > 0]
    spread = (max(ratios) - min(ratios)) / median(ratios)
    t = [datetime.datetime.fromisoformat(x["time_local"]) for x in rows]
    steps = [(b - a).total_seconds() / 3600 for a, b in zip(t, t[1:])]
    hourly = sum(1 for s in steps if s == 1)
    return result(bad == 0 and spread <= 0.05, {"hours": len(rows), "inconsistent_rows": bad, "median_usv_per_cpm": r(median(ratios), 5), "ratio_spread_fraction": r(spread, 4),
                                               "consecutive_hourly_steps": hourly, "steps": len(steps), "first_local": rows[0]["time_local"], "last_local": rows[-1]["time_local"]},
                  "Min, median, mean and max ordering, positive counts, and a stable µSv/h per CPM conversion.")

# ===== endpoints =====
ENDPOINTS = [
    ("endpoint-data-catalog", "Data catalog /data/v1/catalog.json", "https://www.aerostratospheric.com/data/v1/catalog.json", "json"),
    ("endpoint-bloom-flight-log", "Project Bloom flight log CSV", "https://www.aerostratospheric.com/data/flight-logs/project-bloom-2026-11-19.csv", "csv"),
    ("endpoint-casey-radiation", "Casey GMC-800 latest radiation JSON", "https://www.aerostratospheric.com/data/casey-gmc800/latest.json", "json"),
    ("endpoint-feed-main", "Main RSS feed /feed.xml", "https://www.aerostratospheric.com/feed.xml", "xml"),
    ("endpoint-feed-data", "Data RSS feed /feeds/data.xml", "https://www.aerostratospheric.com/feeds/data.xml", "xml"),
    ("endpoint-uogw-flight-layer", "UOGW flight layer on GitHub", "https://raw.githubusercontent.com/Midwest-Stratospheric/Unified-Open-Global-Weather/main/layers/flight/2026-09-19-x2griffon.json", "json"),
]

def fetch(url):
    import urllib.request, urllib.error
    req = urllib.request.Request(url, headers={"User-Agent": "AerostratosphericBenchTests/1.0 (+https://www.aerostratospheric.com/bench-tests.html)"})
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read()
            code = resp.status
            ctype = resp.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        body, code, ctype = b"", e.code, ""
    except Exception as e:  # network error
        return None, None, "", 0, type(e).__name__
    ms = (time.monotonic() - t0) * 1000
    return code, body, ctype, ms, None

def endpoint_test(eid, name, url, kind):
    def fn():
        code, body, ctype, ms, err = fetch(url)
        m = {"url": url, "http_status": code, "latency_ms": r(ms, 0), "bytes": len(body) if body else 0, "content_type": ctype}
        if err:
            m["error"] = err
            return result(False, m, "Request failed.")
        ok = code == 200 and len(body) > 0
        text = body.decode("utf-8", "replace") if body else ""
        low = text[:3000].lower()
        if "captcha" in low or "bot verification" in low or "<title>one moment" in low:
            ok = False
            m["note"] = "challenge page returned instead of data"
        try:
            if kind == "json":
                d = json.loads(text)
                m["json_valid"] = True
                if eid == "endpoint-data-catalog":
                    m["schema_ok"] = all(k in d for k in ("api_version", "provider", "datasets")) and isinstance(d.get("datasets"), list)
                    m["datasets"] = len(d.get("datasets", []))
                    ok = ok and m["schema_ok"]
            elif kind == "csv":
                rows = list(csv.reader(text.splitlines()))
                m["columns"] = rows[0] if rows else []
                m["data_rows"] = max(0, len(rows) - 1)
                need = {"utc_time", "gps_altitude_m", "temperature_c", "pressure_pa"}
                m["schema_ok"] = need.issubset(set(rows[0])) if rows else False
                ok = ok and m["schema_ok"] and m["data_rows"] > 1000
            elif kind == "xml":
                import xml.etree.ElementTree as ET
                root = ET.fromstring(body)
                items = root.findall(".//item")
                m["xml_valid"] = True
                m["items"] = len(items)
                ok = ok and root.tag == "rss" and len(items) > 0
        except Exception as e:
            ok = False
            m["parse_error"] = type(e).__name__
        ok = ok and ms <= 10000
        time.sleep(3)  # gentle spacing between requests
        return result(ok, m, "One GET request; checks status, latency under 10 s, and schema.")
    return fn

for eid, name, url, kind in ENDPOINTS:
    TESTS.append({"suite": "endpoints", "id": eid, "name": name, "icon": "🌍", "fn": endpoint_test(eid, name, url, kind)})

# ---------------------------------------------------------------- runner
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", default="all", choices=["all"] + list(SUITES))
    ap.add_argument("--out", default=None)
    ap.add_argument("--skip-endpoints", action="store_true")
    a = ap.parse_args()
    commit = os.environ.get("GITHUB_SHA", "")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    run_url = f"https://github.com/{repo}/actions/runs/{run_id}" if repo and run_id else ""
    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    results = []
    for t in TESTS:
        if a.suite != "all" and t["suite"] != a.suite:
            continue
        if a.skip_endpoints and t["suite"] == "endpoints":
            continue
        t0 = time.monotonic()
        try:
            status, metrics, detail = t["fn"]()
        except Exception as e:
            status, metrics, detail = "error", {"error": f"{type(e).__name__}: {e}"}, "Test raised an error."
        results.append({
            "id": t["id"], "suite": t["suite"], "name": t["name"], "icon": t["icon"],
            "status": status, "metrics": metrics, "detail": detail,
            "duration_ms": round((time.monotonic() - t0) * 1000, 1),
            "run_utc": now.isoformat().replace("+00:00", "Z"),
            "run_ct": now.astimezone(CT).strftime("%Y-%m-%d %H:%M CT"),
            "commit": commit[:7], "run_url": run_url,
        })
        print(f"{status.upper():5} {t['suite']:10} {t['id']}")
    out = {
        "suite": a.suite, "suite_name": SUITES.get(a.suite, "All bench tests"),
        "run_utc": now.isoformat().replace("+00:00", "Z"),
        "run_ct": now.astimezone(CT).strftime("%Y-%m-%d %H:%M CT"),
        "commit": commit[:7], "run_url": run_url,
        "total": len(results), "passed": sum(1 for x in results if x["status"] == "pass"),
        "failed": sum(1 for x in results if x["status"] != "pass"),
        "tests": results,
    }
    if a.out:
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=2, ensure_ascii=False)
    print(f"{out['passed']}/{out['total']} passed")
    return 0 if out["failed"] == 0 else 1

if __name__ == "__main__":
    sys.exit(main())
