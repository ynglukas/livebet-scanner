
import os
import math
import requests
import pandas as pd
import streamlit as st
from itertools import combinations
from datetime import datetime, timezone

st.set_page_config(page_title="LiveBet Scanner", page_icon="⚽", layout="wide")

# ---------- Data adapters ----------
API_BASE = "https://v3.football.api-sports.io"

def api_get(endpoint, params, api_key):
    response = requests.get(
        f"{API_BASE}/{endpoint}",
        headers={"x-apisports-key": api_key},
        params=params,
        timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get("errors"):
        raise RuntimeError(str(payload["errors"]))
    return payload.get("response", []), response.headers

def stat_value(stats, label):
    for item in stats or []:
        if item.get("type") == label:
            return item.get("value")
    return None

def as_number(value):
    if value is None:
        return 0.0
    if isinstance(value, str):
        value = value.replace("%", "")
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0

def fetch_live_matches(api_key, max_matches=8):
    fixtures, headers = api_get("fixtures", {"live": "all"}, api_key)
    matches = []
    for fixture in fixtures[:max_matches]:
        fid = fixture["fixture"]["id"]
        stats, _ = api_get("fixtures/statistics", {"fixture": fid}, api_key)
        home_stats = stats[0].get("statistics", []) if len(stats) > 0 else []
        away_stats = stats[1].get("statistics", []) if len(stats) > 1 else []
        h = fixture["teams"]["home"]["name"]
        a = fixture["teams"]["away"]["name"]
        matches.append({
            "fixture_id": fid,
            "home": h, "away": a,
            "minute": fixture["fixture"]["status"].get("elapsed") or 0,
            "status": fixture["fixture"]["status"].get("short", ""),
            "home_goals": fixture["goals"]["home"] or 0,
            "away_goals": fixture["goals"]["away"] or 0,
            "home_shots": as_number(stat_value(home_stats, "Total Shots")),
            "away_shots": as_number(stat_value(away_stats, "Total Shots")),
            "home_sot": as_number(stat_value(home_stats, "Shots on Goal")),
            "away_sot": as_number(stat_value(away_stats, "Shots on Goal")),
            "home_corners": as_number(stat_value(home_stats, "Corner Kicks")),
            "away_corners": as_number(stat_value(away_stats, "Corner Kicks")),
            "home_possession": as_number(stat_value(home_stats, "Ball Possession")),
            "away_possession": as_number(stat_value(away_stats, "Ball Possession")),
            "home_red": as_number(stat_value(home_stats, "Red Cards")),
            "away_red": as_number(stat_value(away_stats, "Red Cards")),
            "source": "API-Football",
        })
    return matches, headers

def score_match(m):
    minute = int(m.get("minute", 0))
    total_sot = m["home_sot"] + m["away_sot"]
    total_shots = m["home_shots"] + m["away_shots"]
    corners = m["home_corners"] + m["away_corners"]
    red_cards = m["home_red"] + m["away_red"]
    score_total = m["home_goals"] + m["away_goals"]

    # Transparent screening score, not a calibrated probability.
    score = 0
    score += min(total_sot * 6, 30)
    score += min(total_shots * 1.2, 18)
    score += min(corners * 2, 14)
    score += 8 if total_sot >= 5 else 0
    score += 6 if minute >= 25 and total_shots >= 8 else 0
    score -= 12 * red_cards
    if minute < 15 or minute > 82:
        score -= 12
    if score_total >= 3:
        score -= 10
    score = max(0, min(100, round(score)))

    reasons = []
    if total_sot >= 4: reasons.append(f"{int(total_sot)} shots on target")
    if total_shots >= 9: reasons.append(f"{int(total_shots)} total shots")
    if corners >= 6: reasons.append(f"{int(corners)} corners")
    if red_cards: reasons.append(f"{int(red_cards)} red card(s): volatility")
    if minute < 15: reasons.append("too early for a reliable read")
    if minute > 82: reasons.append("late-game uncertainty")
    if not reasons: reasons.append("limited attacking evidence")

    return score, "; ".join(reasons)

def market_candidates(m, threshold):
    score, reason = score_match(m)
    minute = int(m["minute"])
    total_goals = m["home_goals"] + m["away_goals"]
    total_sot = m["home_sot"] + m["away_sot"]
    total_shots = m["home_shots"] + m["away_shots"]
    red = m["home_red"] + m["away_red"]
    candidates = []

    # These are screening candidates only. Odds are deliberately not fabricated.
    if (25 <= minute <= 78 and total_goals <= 2 and total_sot >= 4
            and total_shots >= 8 and red == 0 and score >= threshold):
        candidates.append({
            "market": "Over 0.5 goals (match)",
            "score": score,
            "evidence": reason,
            "fixture": f'{m["home"]} vs {m["away"]}',
            "fixture_id": m.get("fixture_id"),
        })
    if (25 <= minute <= 78 and total_goals <= 1 and
            m["home_corners"] + m["away_corners"] >= 7 and score >= threshold + 8):
        candidates.append({
            "market": "Over 0.5 goals (match) — corner-led watchlist",
            "score": score - 5,
            "evidence": reason,
            "fixture": f'{m["home"]} vs {m["away"]}',
            "fixture_id": m.get("fixture_id"),
        })
    return candidates

# ---------- UI ----------
st.title("⚽ LiveBet Scanner")
st.caption("In-play football screening • two-leg target 1.50–2.00 • low-risk-value workflow")
st.warning("Decision-support prototype only. No bet is safe or guaranteed. Screening scores are not probabilities; never stake money based on a score alone.")

with st.sidebar:
    st.header("Scanner settings")
    mode = st.radio("Data mode", ["Demo data", "Live API-Football"])
    min_score = st.slider("Minimum screening score", 0, 100, 55, 5)
    min_odds = st.number_input("Accumulator minimum odds", min_value=1.01, max_value=10.0, value=1.50, step=0.05)
    max_odds = st.number_input("Accumulator maximum odds", min_value=1.01, max_value=10.0, value=2.00, step=0.05)
    st.caption("Odds must be entered from your bookmaker. This prototype does not invent or scrape prices.")

demo_matches = [
    {"fixture_id":"DEMO-01","home":"Example Athletic","away":"Sample United","minute":61,"status":"2H","home_goals":0,"away_goals":0,"home_shots":8,"away_shots":5,"home_sot":4,"away_sot":2,"home_corners":5,"away_corners":2,"home_possession":56,"away_possession":44,"home_red":0,"away_red":0,"source":"DEMO"},
    {"fixture_id":"DEMO-02","home":"Test City","away":"Mock Rovers","minute":54,"status":"2H","home_goals":1,"away_goals":0,"home_shots":6,"away_shots":7,"home_sot":3,"away_sot":2,"home_corners":3,"away_corners":4,"home_possession":49,"away_possession":51,"home_red":0,"away_red":0,"source":"DEMO"},
    {"fixture_id":"DEMO-03","home":"Fictional FC","away":"Training Town","minute":72,"status":"2H","home_goals":1,"away_goals":1,"home_shots":7,"away_shots":6,"home_sot":3,"away_sot":3,"home_corners":4,"away_corners":3,"home_possession":52,"away_possession":48,"home_red":0,"away_red":0,"source":"DEMO"},
    {"fixture_id":"DEMO-04","home":"Placeholder SC","away":"Practice FC","minute":38,"status":"2H","home_goals":0,"away_goals":0,"home_shots":5,"away_shots":4,"home_sot":2,"away_sot":2,"home_corners":3,"away_corners":3,"home_possession":50,"away_possession":50,"home_red":0,"away_red":0,"source":"DEMO"},
]

matches = []
data_error = None
remaining = None
if mode == "Demo data":
    matches = demo_matches
    st.info("Demo mode: all teams and statistics below are fictional. Switch to Live API-Football and add your own API key to retrieve real fixtures.")
else:
    key = st.text_input("API-Football key", type="password", help="Get a free key from dashboard.api-football.com. Keep it private.")
    if st.button("Fetch live matches", type="primary"):
        if not key:
            data_error = "Enter your API key first."
        else:
            try:
                matches, headers = fetch_live_matches(key)
                remaining = headers.get("x-ratelimit-requests-remaining", "Not supplied")
                st.session_state["live_matches"] = matches
                st.session_state["remaining"] = remaining
            except Exception as e:
                data_error = f"Could not retrieve live data: {e}"
    matches = st.session_state.get("live_matches", [])
    remaining = st.session_state.get("remaining", remaining)
    if remaining is not None:
        st.caption(f"API requests remaining today (reported by provider): {remaining}")
    if data_error:
        st.error(data_error)
    st.caption("Free API-Football quota is limited. Each selected live fixture may require an additional statistics request. Fetch manually; avoid rapid polling.")

if not matches:
    st.info("No match data loaded yet. Use Demo data to explore the prototype, or fetch live matches.")
    st.stop()

rows = []
candidates = []
for m in matches:
    score, evidence = score_match(m)
    rows.append({
        "Match": f'{m["home"]} vs {m["away"]}',
        "Minute": m["minute"],
        "Score": f'{m["home_goals"]}-{m["away_goals"]}',
        "Shots": int(m["home_shots"] + m["away_shots"]),
        "On target": int(m["home_sot"] + m["away_sot"]),
        "Corners": int(m["home_corners"] + m["away_corners"]),
        "Red cards": int(m["home_red"] + m["away_red"]),
        "Screen score": score,
        "Evidence": evidence,
        "Data": m["source"],
    })
    candidates.extend(market_candidates(m, min_score))

st.subheader("Live match board")
st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

st.subheader("Opportunity watchlist")
if candidates:
    cand_df = pd.DataFrame(candidates).sort_values("score", ascending=False)
    st.dataframe(cand_df[["fixture", "market", "score", "evidence"]], use_container_width=True, hide_index=True)
else:
    st.info("No matches currently meet the screening rules. PASS is a valid result.")

st.subheader("Two-leg accumulator builder")
st.caption("Enter the actual prices shown by your bookmaker. The scanner checks the combined price, but does not claim the legs are independent.")
if len(candidates) >= 2:
    selections = []
    for i, c in enumerate(candidates):
        with st.expander(f'{i+1}. {c["fixture"]} — {c["market"]} (screen {c["score"]}/100)'):
            price = st.number_input("Bookmaker odds", min_value=1.01, max_value=30.0, value=1.50, step=0.01, key=f"odds_{i}")
            selections.append((c, price))
    if len(selections) >= 2:
        options = list(combinations(selections, 2))
        best = None
        for pair in options:
            # Do not allow two markets from the same fixture in one accumulator.
            if pair[0][0].get("fixture_id") == pair[1][0].get("fixture_id"):
                continue
            combined = pair[0][1] * pair[1][1]
            if min_odds <= combined <= max_odds:
                quality = pair[0][0]["score"] + pair[1][0]["score"]
                if best is None or quality > best[0]:
                    best = (quality, pair, combined)
        if best:
            st.success(f"Price range met: combined odds {best[2]:.2f}. This is a candidate for manual review, not an instruction to bet.")
            for c, price in best[1]:
                st.write(f'• {c["fixture"]} — {c["market"]} @ {price:.2f}')
        else:
            st.info("No entered two-leg combination currently falls within your target odds range.")
else:
    st.info("Need at least two screened candidates before building a two-leg shortlist. The app will not manufacture a second leg.")

st.subheader("Manual match analyser")
st.caption("Use this if you want to test a match before connecting a live feed.")
with st.form("manual"):
    col1, col2, col3 = st.columns(3)
    minute = col1.number_input("Minute", 1, 120, 60)
    hg = col2.number_input("Home goals", 0, 15, 0)
    ag = col3.number_input("Away goals", 0, 15, 0)
    c1, c2, c3 = st.columns(3)
    hs = c1.number_input("Home shots on target", 0, 30, 3)
    aws = c2.number_input("Away shots on target", 0, 30, 2)
    corners = c3.number_input("Total corners", 0, 30, 6)
    submitted = st.form_submit_button("Analyse match")
if submitted:
    manual = {"minute":minute,"home_goals":hg,"away_goals":ag,
              "home_sot":hs,"away_sot":aws,"home_shots":hs+2,
              "away_shots":aws+2,"home_corners":corners//2,
              "away_corners":corners-corners//2,"home_red":0,"away_red":0,
              "home":"Manual home","away":"Manual away"}
    sc, why = score_match(manual)
    st.metric("Screening score (not probability)", f"{sc}/100")
    st.write(why)
    if sc >= min_score:
        st.success("Meets the screening threshold. Verify the live context and bookmaker price.")
    else:
        st.warning("Below the screening threshold. PASS unless further evidence changes the assessment.")

st.divider()
st.caption("Version 1.0 prototype • No automatic bet placement • No bankroll or staking advice • Validate the model against historical data before relying on it.")
