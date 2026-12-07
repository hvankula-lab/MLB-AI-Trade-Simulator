#!/usr/bin/env python3
"""
MLB Player Database Builder  (for the MLB AI Trade Simulator)

Run on a machine with internet access:
    pip install requests
    python build_mlb_database.py --out mlb_db
    python build_mlb_database.py --out mlb_test --limit 60 --skip-savant   # quick smoke test

OUTPUT (CSV per table + one combined mlb_database.json), all joined on mlb_id:
  players, hitting, pitching, defense, statcast_batting, statcast_pitching,
  pitch_arsenal, baserunning_sprint_speed, defense_oaa, injuries, contracts,
  prospects, projections_hitting, projections_pitching, trade_values, sources

DATA CLASSES (column `record_type`):
  official            -> MLB Stats API values as returned
  derived             -> arithmetic on official counts (e.g. singles = H-2B-3B-HR)
  third_party_stat    -> Baseball Savant / user-supplied FanGraphs/BBRef/Spotrac files
  model_projection    -> Marcel-style projection computed here (NOT official)
  model_estimate      -> trade value computed here with the assumptions in CONFIG

NOT AVAILABLE FROM THE OFFICIAL API (left null unless you supply a file in ./inputs):
  contracts, service time, MLB Pipeline grades/rankings, OPS+, DRS, UZR, BsR,
  GB%, and (possibly) WAR / wRC+ / xFIP. See inputs/*.csv templates written on first run.
Nothing is estimated for these. Missing = null.
"""
import argparse, csv, datetime as dt, io, json, math, os, re, sys, time
from collections import defaultdict

import requests

API = "https://statsapi.mlb.com/api/v1"
SAVANT = "https://baseballsavant.mlb.com"
CUR = dt.date.today().year
SEASONS = list(range(CUR - 4, CUR + 1))
PROJ_YEARS = list(range(2027, 2032))
TODAY = dt.date.today().isoformat()
UA = {"User-Agent": "mlb-trade-sim-db/1.0 (personal research)"}
SESSION = requests.Session()
SESSION.headers.update(UA)
SOURCES = []

# ---------------------------------------------------------------- CONFIG ---
# Every number below is a MODEL ASSUMPTION, not data. Tune freely.
CONFIG = {
    "dollars_per_war_2026_usd": 8_500_000,   # assumed market price of 1 WAR
    "war_price_inflation": 0.03,             # per year
    "hitter_ballast_pa": 1200,               # Marcel regression-to-mean weight
    "pitcher_ballast_ip": 134,
    "playing_time_decay": 0.96,              # per projection year
    "risk_spread_weight": 0.15,              # penalty per unit of relative uncertainty
    "risk_floor": 0.60,
    "il_days_penalty_cap": 0.15,
    "position_scarcity": defaultdict(lambda: 1.0, {}),   # e.g. {"C": 1.05, "SS": 1.05}
    "roster_fit": defaultdict(lambda: 1.0, {}),          # per-team multipliers, default neutral
    # Prospect value by FV grade (rough public-research ballparks; calibrate yourself)
    "prospect_value_by_fv_usd": {70: 90e6, 65: 65e6, 60: 45e6, 55: 20e6, 50: 9e6, 45: 4e6, 40: 1e6},
}

# ------------------------------------------------------------- UTILITIES ---
def get(url, params=None, text=False, retries=3):
    for i in range(retries):
        try:
            r = SESSION.get(url, params=params, timeout=90)
            if r.status_code == 200:
                return r.text if text else r.json()
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(2 * (i + 1))
                continue
            return None
        except requests.RequestException:
            time.sleep(2 * (i + 1))
    return None

def log_source(dataset, url, note=""):
    SOURCES.append({"dataset": dataset, "url": url, "last_updated": TODAY, "note": note})

def num(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v
    s = str(v).strip()
    if s in ("", "-", "--", "-.--", ".---", "---", "nan", "None"):
        return None
    try:
        return int(s)
    except ValueError:
        try:
            return float(s)
        except ValueError:
            return None

def first(d, *keys):
    for k in keys:
        if k in d and num(d[k]) is not None:
            return num(d[k])
    return None

def ip_dec(v):
    if v is None:
        return None
    try:
        whole, _, frac = str(v).partition(".")
        return int(whole) + int(frac or 0) / 3.0
    except ValueError:
        return None

def height_in(h):
    m = re.match(r"(\d+)'\s*(\d+)", h or "")
    return int(m.group(1)) * 12 + int(m.group(2)) if m else None

def norm_name(s):
    return re.sub(r"[^a-z]", "", (s or "").lower())

def write_csv(path, rows):
    cols = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in cols})

def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))

def chunks(lst, n):
    for i in range(0, len(lst), n):
        yield lst[i:i + n]

# --------------------------------------------------------------- PLAYERS ---
def fetch_roster():
    """40-man rosters (current). Roster status comes from the API's status code."""
    teams = (get(f"{API}/teams", {"sportId": 1, "season": CUR}) or {}).get("teams", [])
    log_source("players/roster", f"{API}/teams/{{teamId}}/roster?rosterType=40Man&season={CUR}")
    roster = {}
    for t in teams:
        data = get(f"{API}/teams/{t['id']}/roster", {"rosterType": "40Man", "season": CUR}) or {}
        for e in data.get("roster", []):
            roster[e["person"]["id"]] = {
                "team_id": t["id"], "team_name": t["name"], "team_abbr": t.get("abbreviation"),
                "roster_status_code": (e.get("status") or {}).get("code"),
                "roster_status": (e.get("status") or {}).get("description"),
                "jersey": e.get("jerseyNumber"),
            }
    return roster

def fetch_people(ids):
    people = []
    for batch in chunks(ids, 50):
        d = get(f"{API}/people", {"personIds": ",".join(map(str, batch))}) or {}
        people += d.get("people", [])
    log_source("players/bio", f"{API}/people?personIds=...")
    return people

# ----------------------------------------------------------------- STATS ---
def fetch_stats_for_season(ids, yr):
    """Returns {(pid, group, team_id, position): merged_stat_dict}"""
    merged = defaultdict(dict)
    full = f"stats(group=[hitting,pitching,fielding],type=[season,seasonAdvanced,sabermetrics],season={yr},sportId=1)"
    basic = f"stats(group=[hitting,pitching,fielding],type=[season,seasonAdvanced],season={yr},sportId=1)"
    for batch in chunks(ids, 40):
        d = get(f"{API}/people", {"personIds": ",".join(map(str, batch)), "hydrate": full})
        if d is None:   # sabermetrics type rejected -> fall back, WAR etc. stay null
            d = get(f"{API}/people", {"personIds": ",".join(map(str, batch)), "hydrate": basic}) or {}
        for p in d.get("people", []):
            for blk in p.get("stats", []):
                g = blk["group"]["displayName"]
                for sp in blk.get("splits", []):
                    tk = (sp.get("team") or {}).get("id")
                    pos = (sp.get("position") or {}).get("abbreviation") if g == "fielding" else None
                    merged[(p["id"], g, tk, pos)].update(sp.get("stat", {}))
    return merged

def hit_row(pid, yr, tk, m):
    h, d, t, hr = (num(m.get(k)) for k in ("hits", "doubles", "triples", "homeRuns"))
    pa, ab, bb, so = (num(m.get(k)) for k in ("plateAppearances", "atBats", "baseOnBalls", "strikeOuts"))
    avg, slg = num(m.get("avg")), num(m.get("slg"))
    iso = num(m.get("iso"))
    if iso is None and avg is not None and slg is not None:
        iso = round(slg - avg, 3)
    return {
        "mlb_id": pid, "season": yr, "team_id": tk, "record_type": "official",
        "g": num(m.get("gamesPlayed")), "pa": pa, "ab": ab, "h": h,
        "singles": (h - d - t - hr) if None not in (h, d, t, hr) else None,
        "doubles": d, "triples": t, "hr": hr, "rbi": num(m.get("rbi")), "runs": num(m.get("runs")),
        "bb": bb, "so": so, "hbp": num(m.get("hitByPitch")), "tb": num(m.get("totalBases")),
        "sb": num(m.get("stolenBases")), "cs": num(m.get("caughtStealing")),
        "avg": avg, "obp": num(m.get("obp")), "slg": slg, "ops": num(m.get("ops")),
        "iso": iso, "babip": num(m.get("babip")),
        "bb_pct": round(bb / pa, 4) if pa and bb is not None else None,   # derived
        "k_pct": round(so / pa, 4) if pa and so is not None else None,    # derived
        "ops_plus": first(m, "opsPlus", "ops+"),                          # usually null here
        "wrc_plus": first(m, "wRcPlus", "wrcPlus", "wRC+"),
        "war": first(m, "war", "WAR"),
    }

def pit_row(pid, yr, tk, m):
    return {
        "mlb_id": pid, "season": yr, "team_id": tk, "record_type": "official",
        "g": num(m.get("gamesPlayed")), "gs": num(m.get("gamesStarted")),
        "ip": m.get("inningsPitched"), "ip_decimal": ip_dec(m.get("inningsPitched")),
        "er": num(m.get("earnedRuns")), "h": num(m.get("hits")), "hr": num(m.get("homeRuns")),
        "era": num(m.get("era")), "whip": num(m.get("whip")),
        "so": num(m.get("strikeOuts")), "bb": num(m.get("baseOnBalls")),
        "k9": num(m.get("strikeoutsPer9Inn")), "bb9": num(m.get("walksPer9Inn")),
        "hr9": num(m.get("homeRunsPer9")),
        "saves": num(m.get("saves")), "holds": num(m.get("holds")),
        "fip": first(m, "fip"), "xfip": first(m, "xfip"), "war": first(m, "war", "WAR"),
        "gb_pct": None, "avg_fastball_velo": None,  # from Savant / user file
    }

def def_row(pid, yr, tk, pos, m):
    return {
        "mlb_id": pid, "season": yr, "team_id": tk, "position": pos, "record_type": "official",
        "g": num(m.get("gamesPlayed")), "gs": num(m.get("gamesStarted")),
        "innings": m.get("innings"), "chances": num(m.get("chances")),
        "putouts": num(m.get("putOuts")), "assists": num(m.get("assists")),
        "errors": num(m.get("errors")), "fielding_pct": num(m.get("fielding")),
        "double_plays": num(m.get("doublePlays")),
        "drs": None, "uzr": None, "bsr": None,   # not in official API
    }

# ---------------------------------------------------------------- SAVANT ---
BAT_SEL = ("player_age,ab,pa,k_percent,bb_percent,batting_avg,slg_percent,on_base_percent,isolated_power,babip,"
           "xba,xslg,woba,xwoba,exit_velocity_avg,launch_angle_avg,sweet_spot_percent,barrel_batted_rate,"
           "hard_hit_percent,whiff_percent,swing_percent,oz_swing_percent,z_swing_percent")
PIT_SEL = ("player_age,p_game,p_formatted_ip,k_percent,bb_percent,p_era,xba,xslg,woba,xwoba,xera,"
           "exit_velocity_avg,launch_angle_avg,barrel_batted_rate,hard_hit_percent,groundballs_percent,"
           "whiff_percent,swing_percent,oz_swing_percent,z_swing_percent")
SAVANT_BOARDS = {
    "statcast_batting": ("/leaderboard/custom", {"type": "batter", "min": 1, "selections": BAT_SEL, "csv": "true"}),
    "statcast_pitching": ("/leaderboard/custom", {"type": "pitcher", "min": 1, "selections": PIT_SEL, "csv": "true"}),
    "pitch_arsenal": ("/leaderboard/pitch-arsenal-stats", {"type": "pitcher", "min": 1, "csv": "true"}),
    "pitch_arsenal_speed": ("/leaderboard/pitch-arsenals", {"type": "avg_speed", "min": 1, "csv": "true"}),
    "pitch_arsenal_spin": ("/leaderboard/pitch-arsenals", {"type": "avg_spin", "min": 1, "csv": "true"}),
    "baserunning_sprint_speed": ("/leaderboard/sprint_speed", {"min": 1, "csv": "true"}),
    "defense_oaa": ("/leaderboard/outs_above_average", {"type": "player", "min": 1, "csv": "true"}),
}

def fetch_savant(valid_ids):
    """Raw pass-through of Savant CSV columns (no column-name guessing), filtered to our player IDs."""
    out = defaultdict(list)
    for name, (path, params) in SAVANT_BOARDS.items():
        log_source(name, SAVANT + path, "Baseball Savant CSV leaderboard; column names are Savant's own")
        for yr in SEASONS:
            p = dict(params, year=yr)
            if name == "defense_oaa":
                p.update({"startYear": yr, "endYear": yr})
            txt = get(SAVANT + path, p, text=True)
            if not txt or txt.lstrip().startswith("<"):
                print(f"  [warn] {name} {yr}: unavailable (blocked or endpoint changed)")
                continue
            for r in csv.DictReader(io.StringIO(txt.lstrip("\ufeff"))):
                pid = num(r.get("player_id") or r.get("entity_id") or r.get("pitcher") or r.get("batter"))
                if pid in valid_ids:
                    row = {"mlb_id": pid, "season": yr, "record_type": "third_party_stat"}
                    row.update({k: (None if v in ("", None) else v) for k, v in r.items()})
                    out[name].append(row)
            time.sleep(0.5)
    return out

# -------------------------------------------------------------- INJURIES ---
def fetch_injuries(ids):
    """Only documented IL transactions. Injury text is the transaction's own verbatim wording."""
    idset = set(ids)
    events = []
    for yr in SEASONS:
        url = f"{API}/transactions"
        d = get(url, {"startDate": f"{yr}-01-01", "endDate": f"{yr}-12-31", "sportId": 1}) or {}
        for t in d.get("transactions", []):
            desc = (t.get("description") or "")
            pid = (t.get("person") or {}).get("id")
            if pid in idset and "injured list" in desc.lower():
                events.append({"pid": pid, "date": t.get("date"), "desc": desc})
    log_source("injuries", f"{API}/transactions?startDate=YYYY-01-01&endDate=YYYY-12-31&sportId=1",
               "IL placements/activations; injury wording verbatim; il_days derived from transaction dates")
    events.sort(key=lambda e: (e["pid"], e["date"] or ""))
    stints, open_ = [], {}
    for e in events:
        low = e["desc"].lower()
        if "placed" in low and pid_ok(e):
            if e["pid"] in open_:   # re-placement without matched activation
                stints.append(open_.pop(e["pid"]))
            open_[e["pid"]] = {"mlb_id": e["pid"], "il_start": e["date"], "il_end": None, "il_days": None,
                               "injury_description_verbatim": e["desc"], "record_type": "official",
                               "status": "unmatched_or_ongoing"}
        elif any(w in low for w in ("activated", "reinstated", "returned")) and e["pid"] in open_:
            s = open_.pop(e["pid"])
            s["il_end"] = e["date"]
            try:
                s["il_days"] = (dt.date.fromisoformat(e["date"]) - dt.date.fromisoformat(s["il_start"])).days
                s["status"] = "matched"
            except (TypeError, ValueError):
                pass
            stints.append(s)
    stints += list(open_.values())
    return stints

def pid_ok(_):
    return True

# ---------------------------------------------------------- INPUT FILES ---
TEMPLATES = {
    "contracts.csv": "mlb_id,full_name,salary_2026_usd,guaranteed_remaining_usd,contract_years,contract_expiration,"
                     "control_through_season,arb_eligible,projected_arb_salaries_usd_total,free_agency_year,"
                     "club_option,player_option,mutual_option,buyout_usd,deferred_usd,no_trade_clause,source_url,retrieved\n",
    "prospects.csv": "mlb_id,full_name,pipeline_rank,age,level,organization,position,eta,hit,power,speed,arm,field,"
                     "fastball_velo,pitch_repertoire,fv,ceiling,floor,source_url,retrieved\n",
    "external_advanced.csv": "mlb_id,season,role,war,wrc_plus,ops_plus,fip,xfip,gb_pct,drs,uzr,bsr,source_url,retrieved\n",
}

def ensure_templates():
    os.makedirs("inputs", exist_ok=True)
    for fn, header in TEMPLATES.items():
        p = os.path.join("inputs", fn)
        if not os.path.exists(p):
            with open(p, "w", encoding="utf-8") as f:
                f.write(header)

def load_by_player(rows, players):
    """Attach mlb_id by name if the file only has names."""
    by_name = {norm_name(p["full_name"]): p["mlb_id"] for p in players}
    out = []
    for r in rows:
        r = dict(r)
        if not num(r.get("mlb_id")):
            r["mlb_id"] = by_name.get(norm_name(r.get("full_name")))
        else:
            r["mlb_id"] = int(num(r["mlb_id"]))
        r["record_type"] = "third_party_stat"
        out.append({k: (None if v == "" else v) for k, v in r.items()})
    return out

# ------------------------------------------------------------ PROJECTIONS ---
W = {CUR: 5, CUR - 1: 4, CUR - 2: 3}

def age_factor(age):
    return 1 + (29 - age) * (0.006 if age < 29 else 0.003)

def consolidate(rows, keys):
    """One record per (mlb_id, season): prefer aggregate row (team_id None); else sum across teams."""
    grp = defaultdict(list)
    for r in rows:
        grp[(r["mlb_id"], r["season"])].append(r)
    out = {}
    for k, rs in grp.items():
        agg = [r for r in rs if r["team_id"] is None]
        if agg:
            out[k] = agg[0]
        else:
            s = {f: sum((r.get(f) or 0) for r in rs) for f in keys}
            s["has_war"] = any(r.get("war") is not None for r in rs)
            if not s["has_war"]:
                s["war"] = None
            out[k] = s
    return out

HIT_KEYS = ["pa", "ab", "h", "bb", "hbp", "tb", "hr", "so", "war"]
PIT_KEYS = ["ip_decimal", "er", "h", "bb", "so", "hr", "war", "g", "gs"]

def band(med, sd):
    return (round(med - 1.28 * sd, 3), round(med, 3), round(med + 1.28 * sd, 3))   # ~10th/50th/90th

def project_hitters(hitting, players):
    cons = consolidate(hitting, HIT_KEYS)
    pos = {p["mlb_id"]: p["position"] for p in players}
    age = {p["mlb_id"]: p["age"] for p in players}
    lg = {k: 0.0 for k in HIT_KEYS}
    lg_pa = 0.0
    for (pid, yr), r in cons.items():
        if yr in W and pos.get(pid) not in (None, "P") and r.get("pa"):
            lg_pa += r["pa"]
            for k in HIT_KEYS:
                lg[k] += r.get(k) or 0
    if not lg_pa:
        return []
    lg_war_ok = any(r.get("war") is not None for r in cons.values())
    out = []
    for pid in {p for (p, _) in cons}:
        if pos.get(pid) == "P" or age.get(pid) is None:
            continue
        seasons = [(yr, cons[(pid, yr)]) for yr in W if (pid, yr) in cons and cons[(pid, yr)].get("pa")]
        total_pa = sum(r["pa"] for _, r in seasons)
        if total_pa < 50:
            continue    # insufficient MLB data -> no projection (not invented)
        den = sum(W[y] * r["pa"] for y, r in seasons)
        ballast = CONFIG["hitter_ballast_pa"]
        rate = {}
        for k in ["ab", "h", "bb", "hbp", "tb", "hr", "so"]:
            rate[k] = (sum(W[y] * (r.get(k) or 0) for y, r in seasons) + lg[k] / lg_pa * ballast) / (den + ballast)
        war_seasons = [(y, r) for y, r in seasons if r.get("war") is not None]
        wden = sum(W[y] * r["pa"] for y, r in war_seasons)
        rate["war"] = ((sum(W[y] * r["war"] for y, r in war_seasons) + lg["war"] / lg_pa * ballast) / (wden + ballast)
                       if war_seasons and lg_war_ok else None)
        pa1 = cons.get((pid, 2026), {}).get("pa") or 0
        pa2 = cons.get((pid, 2025), {}).get("pa") or 0
        base_pa = 200 + 0.5 * pa1 + 0.1 * pa2
        for i, yr in enumerate(PROJ_YEARS):
            k = i + 1
            a = age[pid] + k
            f = age_factor(a) / age_factor(age[pid] - 1)
            pa = base_pa * CONFIG["playing_time_decay"] ** i
            ab, h = rate["ab"] * pa, rate["h"] * f * pa
            bb, hbp, tb = rate["bb"] * f * pa, rate["hbp"] * pa, rate["tb"] * f * pa
            hr, so = rate["hr"] * f * pa, rate["so"] / f * pa
            avg, obp, slg = h / ab, (h + bb + hbp) / pa, tb / ab
            widen = 1 + 0.15 * (k - 1)
            sd_avg = math.sqrt(avg * (1 - avg) / ab) * widen
            sd_obp = math.sqrt(obp * (1 - obp) / pa) * widen
            sd_slg = 1.6 * sd_avg
            row = {"mlb_id": pid, "season": yr, "role": "hitter", "record_type": "model_projection",
                   "method": "Marcel-style (5/4/3 weights, 1200 PA regression, linear aging); heuristic uncertainty",
                   "age": a, "aging_adjustment": round(f, 4),
                   "regression_weight": round(ballast / (den + ballast), 3),
                   "expected_playing_time_pa": round(pa)}
            for name, med, sd in [("pa", pa, 0.12 * pa * widen), ("avg", avg, sd_avg), ("obp", obp, sd_obp),
                                  ("slg", slg, sd_slg), ("hr", hr, math.sqrt(hr) * widen),
                                  ("so", so, math.sqrt(so) * widen), ("bb", bb, math.sqrt(bb) * widen)]:
                lo, md, hi = band(med, sd)
                row.update({f"{name}_floor": lo, f"{name}_median": md, f"{name}_ceiling": hi})
            row["ops_floor"] = round(row["obp_floor"] + row["slg_floor"], 3)
            row["ops_median"] = round(row["obp_median"] + row["slg_median"], 3)
            row["ops_ceiling"] = round(row["obp_ceiling"] + row["slg_ceiling"], 3)
            if rate["war"] is not None:
                w = rate["war"] * f * pa
                lo, md, hi = band(w, 0.9 * pa / 600 + 0.25 * (k - 1))
                row.update({"war_floor": lo, "war_median": md, "war_ceiling": hi})
            out.append(row)
    return out

def project_pitchers(pitching, players):
    cons = consolidate(pitching, PIT_KEYS)
    age = {p["mlb_id"]: p["age"] for p in players}
    lg = {k: 0.0 for k in PIT_KEYS}
    for (pid, yr), r in cons.items():
        if yr in W and r.get("ip_decimal"):
            for k in PIT_KEYS:
                lg[k] += r.get(k) or 0
    lg_ip = lg["ip_decimal"]
    if not lg_ip:
        return []
    lg_war_ok = any(r.get("war") is not None for r in cons.values())
    lg_era = 9 * lg["er"] / lg_ip
    c_fip = lg_era - (13 * lg["hr"] + 3 * lg["bb"] - 2 * lg["so"]) / lg_ip   # derived FIP constant (ignores HBP)
    out = []
    for pid in {p for (p, _) in cons}:
        if age.get(pid) is None:
            continue
        seasons = [(y, cons[(pid, y)]) for y in W if (pid, y) in cons and cons[(pid, y)].get("ip_decimal")]
        if sum(r["ip_decimal"] for _, r in seasons) < 10:
            continue
        den = sum(W[y] * r["ip_decimal"] for y, r in seasons)
        ballast = CONFIG["pitcher_ballast_ip"]
        rate = {k: (sum(W[y] * (r.get(k) or 0) for y, r in seasons) + lg[k] / lg_ip * ballast) / (den + ballast)
                for k in ["er", "h", "bb", "so", "hr"]}
        war_seasons = [(y, r) for y, r in seasons if r.get("war") is not None]
        wden = sum(W[y] * r["ip_decimal"] for y, r in war_seasons)
        rate["war"] = ((sum(W[y] * r["war"] for y, r in war_seasons) + lg["war"] / lg_ip * ballast) / (wden + ballast)
                       if war_seasons and lg_war_ok else None)
        recent = [r for _, r in seasons][:2]
        starter = sum(r.get("gs") or 0 for r in recent) >= 0.5 * max(1, sum(r.get("g") or 0 for r in recent))
        ip1 = cons.get((pid, 2026), {}).get("ip_decimal") or 0
        ip2 = cons.get((pid, 2025), {}).get("ip_decimal") or 0
        base_ip = (60 if starter else 25) + 0.5 * ip1 + 0.1 * ip2
        for i, yr in enumerate(PROJ_YEARS):
            k = i + 1
            a = age[pid] + k
            f = age_factor(a) / age_factor(age[pid] - 1)
            ip = base_ip * CONFIG["playing_time_decay"] ** i
            er, h, bb, hr, so = (rate["er"] / f * ip, rate["h"] / f * ip, rate["bb"] / f * ip,
                                 rate["hr"] / f * ip, rate["so"] * f * ip)
            era, whip = 9 * er / ip, (h + bb) / ip
            fip = (13 * hr + 3 * bb - 2 * so) / ip + c_fip
            widen = 1 + 0.15 * (k - 1)
            sd_era = (0.9 * math.sqrt(150 / ip) + 0.1 * (k - 1))
            row = {"mlb_id": pid, "season": yr, "role": "pitcher_starter" if starter else "pitcher_reliever",
                   "record_type": "model_projection",
                   "method": "Marcel-style (5/4/3 weights, 134 IP regression, linear aging); FIP uses derived constant; heuristic uncertainty",
                   "age": a, "aging_adjustment": round(f, 4),
                   "regression_weight": round(ballast / (den + ballast), 3), "expected_playing_time_ip": round(ip, 1)}
            for name, med, sd in [("ip", ip, 0.25 * ip * widen), ("era", era, sd_era), ("fip", fip, sd_era * 0.8),
                                  ("whip", whip, 0.12 * widen), ("so", so, math.sqrt(so) * widen),
                                  ("bb", bb, math.sqrt(bb) * widen)]:
                lo, md, hi = band(med, sd)
                row.update({f"{name}_floor": lo, f"{name}_median": md, f"{name}_ceiling": hi})
            if rate["war"] is not None:
                w = rate["war"] * f * ip
                lo, md, hi = band(w, 0.9 * ip / 180 + 0.25 * (k - 1))
                row.update({"war_floor": lo, "war_median": md, "war_ceiling": hi})
            out.append(row)
    return out

# ------------------------------------------------------------ TRADE VALUE ---
def trade_values(players, proj_h, proj_p, contracts, prospects, injuries):
    war = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0, 0.0, False]))
    for r in proj_h + proj_p:
        if r.get("war_median") is not None:
            v = war[r["mlb_id"]][r["season"]]
            v[0] += r["war_floor"]; v[1] += r["war_median"]; v[2] += r["war_ceiling"]; v[3] = True
    con = {c["mlb_id"]: c for c in contracts if c.get("mlb_id")}
    pro = {c["mlb_id"]: c for c in prospects if c.get("mlb_id")}
    il_days = defaultdict(int)
    for s in injuries:
        if s.get("il_days") and s["il_start"] and s["il_start"][:4] in ("2024", "2025", "2026"):
            il_days[s["mlb_id"]] += s["il_days"]
    out = []
    for p in players:
        pid = p["mlb_id"]
        c = con.get(pid, {})
        end = num(c.get("control_through_season"))
        guaranteed = num(c.get("guaranteed_remaining_usd"))
        arb = num(c.get("projected_arb_salaries_usd_total"))
        cost = (guaranteed or 0) + (arb or 0) if (guaranteed is not None or arb is not None) else None
        yrs = [y for y in PROJ_YEARS if end and y <= end]
        w = war.get(pid)
        row = {"mlb_id": pid, "full_name": p["full_name"], "record_type": "model_estimate",
               "projected_war_controlled_years_median": None, "dollar_value_of_war_usd": None,
               "remaining_contract_cost_usd": cost, "surplus_value_usd": None,
               "prospect_value_usd": None, "positional_scarcity": CONFIG["position_scarcity"][p["position"]],
               "roster_fit": CONFIG["roster_fit"][p["team_abbr"]], "risk_adjustment": None,
               "total_estimated_trade_value_usd": None, "notes": []}
        if w and yrs:
            med = sum(w[y][1] for y in yrs if y in w)
            spread = sum(w[y][2] - w[y][0] for y in yrs if y in w)
            rel = spread / (sum(abs(w[y][1]) for y in yrs if y in w) + 1.0)
            risk = max(CONFIG["risk_floor"], 1 - CONFIG["risk_spread_weight"] * rel)
            risk *= 1 - min(CONFIG["il_days_penalty_cap"], 0.3 * il_days[pid] / (3 * 162))
            dollars = sum(w[y][1] * CONFIG["dollars_per_war_2026_usd"] *
                          (1 + CONFIG["war_price_inflation"]) ** (y - 2026) for y in yrs if y in w)
            adj = dollars * risk * row["positional_scarcity"] * row["roster_fit"]
            row.update({"projected_war_controlled_years_median": round(med, 2),
                        "dollar_value_of_war_usd": round(dollars), "risk_adjustment": round(risk, 3)})
            if cost is not None:
                row["surplus_value_usd"] = round(adj - cost)
            else:
                row["notes"].append("contract cost unavailable -> surplus null")
            row["_adj"] = adj
        else:
            row["notes"].append("needs projected WAR and control_through_season (inputs/contracts.csv)")
        pr = pro.get(pid)
        if pr and num(pr.get("fv")):
            fv = int(num(pr["fv"]))
            row["prospect_value_usd"] = CONFIG["prospect_value_by_fv_usd"].get(fv)
        if row.get("surplus_value_usd") is not None or row["prospect_value_usd"] is not None:
            row["total_estimated_trade_value_usd"] = round((row.get("surplus_value_usd") or 0) +
                                                           (row["prospect_value_usd"] or 0))
        row.pop("_adj", None)
        row["notes"] = "; ".join(row["notes"]) or None
        out.append(row)
    return out

# ------------------------------------------------------------------ MAIN ---
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="mlb_db")
    ap.add_argument("--limit", type=int, default=0, help="only first N players (testing)")
    ap.add_argument("--skip-savant", action="store_true")
    ap.add_argument("--skip-injuries", action="store_true")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    ensure_templates()

    print("Fetching 40-man rosters...")
    roster = fetch_roster()
    ids = sorted(roster)[: a.limit or None]
    print(f"{len(ids)} players")

    print("Fetching bios...")
    players = []
    for p in fetch_people(ids):
        r = roster[p["id"]]
        players.append({
            "mlb_id": p["id"], "full_name": p.get("fullName"), "team_id": r["team_id"], "team_name": r["team_name"],
            "team_abbr": r["team_abbr"], "position": (p.get("primaryPosition") or {}).get("abbreviation"),
            "secondary_positions": None, "age": p.get("currentAge"), "birth_date": p.get("birthDate"),
            "height": p.get("height"), "height_in": height_in(p.get("height")), "weight_lb": p.get("weight"),
            "bats": (p.get("batSide") or {}).get("code"), "throws": (p.get("pitchHand") or {}).get("code"),
            "mlb_debut": p.get("mlbDebutDate"), "service_time": None,
            "roster_status": r["roster_status"], "roster_status_code": r["roster_status_code"],
            "on_active_roster": r["roster_status_code"] == "A", "jersey": r["jersey"],
            "record_type": "official",
        })

    hitting, pitching, defense = [], [], []
    for yr in SEASONS:
        print(f"Fetching MLB Stats API stats for {yr}...")
        for (pid, g, tk, pos), m in fetch_stats_for_season(ids, yr).items():
            if g == "hitting" and m.get("plateAppearances") is not None:
                hitting.append(hit_row(pid, yr, tk, m))
            elif g == "pitching" and m.get("inningsPitched") is not None:
                pitching.append(pit_row(pid, yr, tk, m))
            elif g == "fielding" and pos:
                defense.append(def_row(pid, yr, tk, pos, m))
    log_source("hitting/pitching/defense",
               f"{API}/people?personIds=...&hydrate=stats(group=[hitting,pitching,fielding],type=[season,seasonAdvanced,sabermetrics],season=YYYY,sportId=1)",
               "WAR/wRC+/FIP/xFIP only present if API returns the sabermetrics block; otherwise null")

    # secondary positions = other positions with >=10 games in 2024-2026 (derived from official fielding rows)
    games = defaultdict(lambda: defaultdict(int))
    for d in defense:
        if d["season"] >= 2024:
            games[d["mlb_id"]][d["position"]] += d.get("g") or 0
    for p in players:
        sec = [k for k, v in games[p["mlb_id"]].items() if v >= 10 and k != p["position"]]
        p["secondary_positions"] = "|".join(sorted(sec)) or None

    # user-supplied third-party advanced stats (FanGraphs / BBRef exports mapped to mlb_id)
    ext = load_by_player(read_csv("inputs/external_advanced.csv"), players)
    for e in ext:
        tgt = hitting if e.get("role") == "hitter" else pitching
        for r in tgt:
            if r["mlb_id"] == e["mlb_id"] and r["season"] == num(e.get("season")) and r["team_id"] in (None, r["team_id"]):
                for k in ("war", "wrc_plus", "ops_plus", "fip", "xfip", "gb_pct"):
                    if k in r and num(e.get(k)) is not None:
                        r[k] = num(e[k])

    savant = {} if a.skip_savant else fetch_savant(set(ids))
    injuries = [] if a.skip_injuries else fetch_injuries(ids)

    contracts = load_by_player(read_csv("inputs/contracts.csv"), players)
    prospects = load_by_player(read_csv("inputs/prospects.csv"), players)
    for s in ("contracts", "prospects", "external_advanced"):
        log_source(s, f"inputs/{s}.csv", "User-supplied (e.g. Spotrac/Cot's/MLB Pipeline/FanGraphs); see source_url column")

    print("Building projections...")
    proj_h = project_hitters(hitting, players)
    proj_p = project_pitchers(pitching, players)
    log_source("projections", "computed locally", "Marcel-style model; NOT official; see method column")
    tv = trade_values(players, proj_h, proj_p, contracts, prospects, injuries)
    log_source("trade_values", "computed locally", "Assumptions in CONFIG; NOT official")

    tables = {
        "players": players, "hitting": hitting, "pitching": pitching, "defense": defense,
        **{k: v for k, v in savant.items()}, "injuries": injuries, "contracts": contracts, "prospects": prospects,
        "projections_hitting": proj_h, "projections_pitching": proj_p, "trade_values": tv, "sources": SOURCES,
    }
    for name, rows in tables.items():
        write_csv(os.path.join(a.out, f"{name}.csv"), rows)
        print(f"  {name}: {len(rows)} rows")
    meta = {"generated": TODAY, "seasons": SEASONS, "projection_years": PROJ_YEARS,
            "config_assumptions": {k: (v if not isinstance(v, defaultdict) else dict(v)) for k, v in CONFIG.items()}}
    with open(os.path.join(a.out, "mlb_database.json"), "w", encoding="utf-8") as f:
        json.dump({"meta": meta, "tables": tables}, f, default=str)
    print("Done ->", a.out)

if __name__ == "__main__":
    main()