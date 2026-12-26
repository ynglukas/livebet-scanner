import math
import os
import re
from datetime import datetime
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple

import requests
import streamlit as st

# LiveBet Scanner — experimental screening tool, not a betting guarantee.
SPORTMONKS_URL = "https://api.sportmonks.com/v3/football/livescores/inplay"
ODDSRELAY_URL = "https://api.oddsrelay.io/v2/odds/raw"
TIMEOUT = 25
REFRESH_SECONDS = 60

st.set_page_config(page_title="LiveBet Scanner", page_icon="⚽", layout="wide")
st.title("⚽ LiveBet Scanner")
st.caption("Automatic live football screening • Sportmonks statistics + SportyBet Nigeria odds")


def secret(name: str) -> Optional[str]:
    try:
        value = st.secrets.get(name)
    except Exception:
        value = None
    value = value or os.environ.get(name)
    return str(value).strip() if value else None


def relation_list(value: Any) -> List[Dict[str, Any]]:
    if isinstance(value, list):
        return [x for x in value if isinstance(x, dict)]
    if isinstance(value, dict):
        data = value.get("data")
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]
        if isinstance(data, dict):
            return [data]
    return []


def as_int(value: Any, default: Optional[int] = None) -> Optional[int]:
    try:
        if value is None or value == "":
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def as_float(value: Any) -> Optional[float]:
    try:
        if value is None or value == "":
            return None
        return float(str(value).replace("%", "").replace(",", "."))
    except (TypeError, ValueError):
        return None


def fetch_json(url: str, headers: Dict[str, str], params: Dict[str, Any]) -> Dict[str, Any]:
    response = requests.get(url, headers=headers, params=params, timeout=TIMEOUT)
    messages = {
        401: "Authentication failed (401). Check the relevant API key in Streamlit Secrets.",
        402: "The API reports insufficient balance or plan allowance (402).",
        403: "Access denied (403). Check that your subscription includes this endpoint/data.",
        429: "Rate limit reached (429). Wait for the next refresh before retrying.",
    }
    if response.status_code in messages:
        raise RuntimeError(messages[response.status_code])
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise RuntimeError("The API returned an unexpected response format.")
    return payload


def fetch_fixtures(token: str) -> List[Dict[str, Any]]:
    payload = fetch_json(
        SPORTMONKS_URL,
        {"Authorization": token, "Accept": "application/json"},
        {"include": "participants;scores;state;statistics.type;events.type;league"},
    )
    return payload.get("data") or []


def fetch_odds(key: str) -> List[Dict[str, Any]]:
    payload = fetch_json(
        ODDSRELAY_URL,
        {"Authorization": f"Bearer {key}", "Accept": "application/json", "Accept-Encoding": "gzip"},
        {"region": "ng", "sports": "soccer", "bookmakers": "sportybet_ng", "inPlay": "only", "limit": 250},
    )
    data = payload.get("data", [])
    return data if isinstance(data, list) else []


def norm_team(name: Any) -> str:
    value = str(name or "").lower()
    value = re.sub(r"\b(fc|sc|afc|cf|club)\b", " ", value)
    return re.sub(r"[^a-z0-9]", "", value)


def match_odds_event(home: str, away: str, events: List[Dict[str, Any]]) -> Tuple[Optional[Dict[str, Any]], float]:
    """Only accept same home/away orientation; reversed fixtures are unsafe to auto-match."""
    h, a = norm_team(home), norm_team(away)
    if not h or not a:
        return None, 0.0
    best, best_score = None, 0.0
    for event in events:
        oh, oa = norm_team(event.get("home_team")), norm_team(event.get("away_team"))
        if not oh or not oa:
            continue
        score = (SequenceMatcher(None, h, oh).ratio() + SequenceMatcher(None, a, oa).ratio()) / 2
        if score > best_score:
            best, best_score = event, score
    return (best, best_score) if best_score >= 0.88 else (None, best_score)


def extract_prices(event: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    prices: List[Dict[str, Any]] = []
    if not event:
        return prices
    for bookmaker in event.get("bookmakers", []) or []:
        book_key = str(bookmaker.get("key", "")).lower()
        if book_key and book_key != "sportybet_ng":
            continue
        for market in bookmaker.get("markets", []) or []:
            market_key = str(market.get("key", "")).lower()
            for outcome in market.get("outcomes", []) or []:
                odds = as_float(outcome.get("price") or outcome.get("odds"))
                if odds and odds > 1.0:
                    prices.append({
                        "market": market_key,
                        "selection": str(outcome.get("name") or outcome.get("side") or outcome.get("label") or "Unknown"),
                        "odds": odds,
                        "point": as_float(outcome.get("point")),
                        "updated": market.get("last_update") or bookmaker.get("last_update"),
                    })
    return prices


def get_teams(fixture: Dict[str, Any]) -> Tuple[str, str, Dict[str, str], Dict[str, str]]:
    participants = relation_list(fixture.get("participants"))
    sides: Dict[str, str] = {}
    names: Dict[str, str] = {}
    for p in participants:
        pid = str(p.get("id", ""))
        name = str(p.get("name") or p.get("short_code") or "Unknown")
        side = str((p.get("meta") or {}).get("location", "")).lower()
        if pid:
            names[pid] = name
            if side in ("home", "away"):
                sides[pid] = side
    home = next((names[k] for k, v in sides.items() if v == "home"), "")
    away = next((names[k] for k, v in sides.items() if v == "away"), "")
    if not home and participants:
        home = str(participants[0].get("name") or "Unknown")
    if not away and len(participants) > 1:
        away = str(participants[1].get("name") or "Unknown")
    return home or "Unknown", away or "Unknown", sides, names


def get_score(fixture: Dict[str, Any], sides: Dict[str, str]) -> Tuple[int, int]:
    goals = {"home": 0, "away": 0}
    candidates = []
    for item in relation_list(fixture.get("scores")):
        desc = str(item.get("description") or "").lower()
        # Prefer the current/live score, but retain rows without a description.
        if desc and not any(x in desc for x in ("current", "live")):
            continue
        score = item.get("score") if isinstance(item.get("score"), dict) else {}
        value = as_int(score.get("goals", item.get("goals")))
        participant = score.get("participant", item.get("participant_id", item.get("participant")))
        if isinstance(participant, dict):
            participant = participant.get("id")
        side = sides.get(str(participant), "")
        if side and value is not None:
            candidates.append((side, value))
    for side, value in candidates:
        goals[side] = value
    # Some API responses expose a simple aggregate score object.
    if not candidates:
        for item in relation_list(fixture.get("scores")):
            score = item.get("score") if isinstance(item.get("score"), dict) else {}
            participant = str(score.get("participant") or item.get("participant") or "").lower()
            value = as_int(score.get("goals", item.get("goals")))
            if value is not None:
                if "home" in participant:
                    goals["home"] = value
                elif "away" in participant:
                    goals["away"] = value
    return goals["home"], goals["away"]


def get_minute(fixture: Dict[str, Any]) -> Optional[int]:
    state = fixture.get("state") if isinstance(fixture.get("state"), dict) else {}
    for value in (fixture.get("minute"), state.get("minute"), state.get("elapsed"), state.get("time")):
        if isinstance(value, dict):
            value = value.get("minute") or value.get("elapsed") or value.get("current")
        minute = as_int(value)
        if minute is not None and 0 <= minute <= 130:
            return minute
    mins = [as_int(e.get("minute") or e.get("time")) for e in relation_list(fixture.get("events"))]
    mins = [m for m in mins if m is not None]
    return max(mins) if mins else None


def stat_number(stat: Dict[str, Any]) -> Optional[float]:
    value = stat.get("value", stat.get("data"))
    if isinstance(value, dict):
        value = value.get("value", value.get("total", value.get("display")))
    return as_float(value)


def get_stats(fixture: Dict[str, Any], sides: Dict[str, str]) -> Dict[str, Dict[str, float]]:
    result: Dict[str, Dict[str, float]] = {"home": {}, "away": {}}
    for stat in relation_list(fixture.get("statistics")):
        side = sides.get(str(stat.get("participant_id", "")))
        if not side:
            continue
        typ = stat.get("type") if isinstance(stat.get("type"), dict) else {}
        name = str(typ.get("name") or stat.get("name") or "").lower()
        value = stat_number(stat)
        if value is None:
            continue
        if "shot" in name and ("on target" in name or "on-target" in name):
            key = "sot"
        elif "shot" in name:
            key = "shots"
        elif "corner" in name:
            key = "corners"
        elif "dangerous attack" in name:
            key = "dangerous_attacks"
        elif "possession" in name:
            key = "possession"
        else:
            continue
        result[side][key] = value
    return result


def screen_score(minute: Optional[int], stats: Dict[str, Dict[str, float]], hg: int, ag: int) -> Tuple[int, List[str]]:
    shots = sum(stats[s].get("shots", 0) for s in ("home", "away"))
    sot = sum(stats[s].get("sot", 0) for s in ("home", "away"))
    corners = sum(stats[s].get("corners", 0) for s in ("home", "away"))
    score, reasons = 0, []
    if shots >= 12:
        score += 25; reasons.append(f"High shot volume ({shots:.0f})")
    elif shots >= 8:
        score += 15; reasons.append(f"Moderate shot volume ({shots:.0f})")
    if sot >= 4:
        score += 30; reasons.append(f"Shots on target ({sot:.0f})")
    elif sot >= 2:
        score += 15; reasons.append(f"Some shots on target ({sot:.0f})")
    if corners >= 6:
        score += 15; reasons.append(f"Corner activity ({corners:.0f})")
    elif corners >= 3:
        score += 8; reasons.append(f"Some corners ({corners:.0f})")
    if minute is not None and 25 <= minute <= 75:
        score += 10; reasons.append("Useful screening time window")
    if abs(hg - ag) <= 1:
        score += 10; reasons.append("Close scoreline")
    return min(score, 100), reasons


def poisson_prob_at_least(k: int, lam: float) -> float:
    if k <= 0:
        return 1.0
    cdf = sum(math.exp(-lam) * lam**i / math.factorial(i) for i in range(k))
    return max(0.0, min(1.0, 1.0 - cdf))


def parse_goal_line(market: str, selection: str, point: Optional[float]) -> Optional[Tuple[str, float]]:
    text = f"{market} {selection}".lower().replace("_", " ")
    if not any(x in text for x in ("total", "over", "under", "goals")):
        return None
    line = point
    if line is None:
        match = re.search(r"(?:over|under|total|goals?)\s*([0-9]+(?:\.[0-9]+)?)", text)
        if match:
            line = float(match.group(1))
    if line is None or abs(line * 2 - round(line * 2)) > 1e-8:
        # This simple model handles half-goal totals only; skip push-capable whole lines.
        return None
    if "over" in text:
        return "over", line
    if "under" in text:
        return "under", line
    return None


def model_over_probability(minute: int, total_goals: int, stats: Dict[str, Dict[str, float]], line: float) -> Optional[float]:
    """Transparent rough Poisson proxy. It is NOT a trained/calibrated prediction model."""
    shots = sum(stats[s].get("shots", 0) for s in ("home", "away"))
    sot = sum(stats[s].get("sot", 0) for s in ("home", "away"))
    corners = sum(stats[s].get("corners", 0) for s in ("home", "away"))
    if shots == 0 and sot == 0:
        return None
    remaining = max(0.0, (90 - minute) / 90)
    # Conservative baseline, adjusted modestly for observed attacking activity.
    pressure = min(1.8, 0.75 + 0.035 * min(shots, 25) + 0.10 * min(sot, 10) + 0.012 * min(corners, 15))
    expected_remaining_goals = 1.35 * remaining * pressure
    needed = math.floor(line - total_goals) + 1
    p_over = poisson_prob_at_least(needed, expected_remaining_goals)
    return p_over


def build_value_candidates(prices: List[Dict[str, Any]], minute: Optional[int], hg: int, ag: int,
                           stats: Dict[str, Dict[str, float]], min_ev: float) -> List[Dict[str, Any]]:
    candidates = []
    if minute is None:
        return candidates
    for price in prices:
        parsed = parse_goal_line(price["market"], price["selection"], price.get("point"))
        if not parsed:
            continue
        side, line = parsed
        p_over = model_over_probability(minute, hg + ag, stats, line)
        if p_over is None:
            continue
        p_model = p_over if side == "over" else 1.0 - p_over
        implied = 1.0 / price["odds"]
        ev = (p_model * price["odds"]) - 1.0
        if ev >= min_ev:
            candidates.append({**price, "model_probability": p_model, "implied_probability": implied, "ev": ev})
    return sorted(candidates, key=lambda x: x["ev"], reverse=True)


# Sidebar settings
with st.sidebar:
    st.header("Connections")
    st.write("Match statistics: Sportmonks")
    st.write("Bookmaker odds: OddsRelay → SportyBet NG")
    st.caption("API keys are read from Streamlit Secrets or environment variables; never displayed.")
    manual_refresh = st.button("↻ Refresh now", type="primary", use_container_width=True)
    st.divider()
    st.header("Filters")
    min_minute = st.slider("Earliest minute", 1, 80, 15)
    max_minute = st.slider("Latest minute", 20, 90, 80)
    min_screen = st.slider("Minimum screening score", 0, 100, 45)
    min_ev_pct = st.slider("Minimum experimental EV (%)", 0, 30, 5, 1)
    st.caption("Higher filters reduce the number of candidates. No bet is guaranteed.")

sportmonks_key = secret("SPORTMONKS_API_TOKEN")
oddsrelay_key = secret("ODDSRELAY_API_KEY")
if not sportmonks_key:
    st.error("SPORTMONKS_API_TOKEN is missing. Add it under Streamlit Cloud → App settings → Secrets.")
    st.code('SPORTMONKS_API_TOKEN = "your_token"\nODDSRELAY_API_KEY = "your_key"', language="toml")
    st.stop()

if manual_refresh:
    st.session_state.pop("last_fetch", None)


def refresh_data() -> None:
    now = datetime.now().astimezone().strftime("%H:%M:%S")
    try:
        st.session_state.fixtures = fetch_fixtures(sportmonks_key)
        st.session_state.fixture_error = None
        st.session_state.last_fixture_refresh = now
    except Exception as exc:
        st.session_state.fixture_error = str(exc)
    if oddsrelay_key:
        try:
            st.session_state.odds_events = fetch_odds(oddsrelay_key)
            st.session_state.odds_error = None
            st.session_state.last_odds_refresh = now
        except Exception as exc:
            st.session_state.odds_error = str(exc)
    else:
        st.session_state.odds_events = []
        st.session_state.odds_error = "ODDSRELAY_API_KEY is missing from Streamlit Secrets."


@st.fragment(run_every=f"{REFRESH_SECONDS}s")
def live_dashboard() -> None:
    # Keep refreshes within the fragment so the whole page does not disappear.
    if "fixtures" not in st.session_state or manual_refresh:
        refresh_data()
    elif not st.session_state.get("fixture_error"):
        # Refresh once per fragment cycle. Streamlit reruns this fragment every 60 seconds.
        refresh_data()

    if st.session_state.get("fixture_error"):
        st.error(f"Sportmonks: {st.session_state.fixture_error}")
        if "fixtures" not in st.session_state:
            return
    if st.session_state.get("odds_error"):
        st.warning(f"SportyBet odds feed: {st.session_state.odds_error}")

    fixtures = st.session_state.get("fixtures", []) or []
    odds_events = st.session_state.get("odds_events", []) or []
    st.caption(
        f"Auto-refresh: {REFRESH_SECONDS}s · Sportmonks: {st.session_state.get('last_fixture_refresh', '—')} · "
        f"Odds: {st.session_state.get('last_odds_refresh', '—')}"
    )
    total_matches = len(fixtures)
    st.subheader(f"Live matches ({total_matches})")
    if not fixtures:
        st.info("No in-play fixtures were returned by Sportmonks at this refresh.")
        return

    results = []
    snapshot_store = st.session_state.get("stat_snapshots", {})
    new_snapshots = {}
    for fixture in fixtures:
        home, away, sides, _ = get_teams(fixture)
        hg, ag = get_score(fixture, sides)
        minute = get_minute(fixture)
        stats = get_stats(fixture, sides)
        score, reasons = screen_score(minute, stats, hg, ag)
        fixture_id = str(fixture.get("id", f"{home}-{away}"))
        totals = {k: sum(stats[s].get(k, 0) for s in ("home", "away")) for k in ("shots", "sot", "corners")}
        previous = snapshot_store.get(fixture_id)
        deltas = {k: totals[k] - previous.get(k, totals[k]) for k in totals} if previous else {k: 0 for k in totals}
        new_snapshots[fixture_id] = totals
        if previous:
            pressure = "RISING" if (deltas["shots"] + 2*deltas["sot"] + deltas["corners"] >= 3 or deltas["sot"] >= 1) else "FLAT / FALLING"
        else:
            pressure = "BASELINE — waiting for next refresh"
        has_stats = any(k in stats[s] for s in ("home", "away") for k in ("shots", "sot", "corners"))
        in_window = minute is not None and min_minute <= minute <= max_minute
        odds_event, match_confidence = match_odds_event(home, away, odds_events)
        prices = extract_prices(odds_event)
        candidates = build_value_candidates(prices, minute, hg, ag, stats, min_ev_pct / 100) if in_window and score >= min_screen else []
        league = fixture.get("league") or {}
        league_name = league.get("name", "") if isinstance(league, dict) else ""
        results.append({
            "fixture": fixture, "home": home, "away": away, "hg": hg, "ag": ag,
            "minute": minute, "stats": stats, "score": score, "reasons": reasons,
            "totals": totals, "deltas": deltas, "pressure": pressure, "has_stats": has_stats,
            "in_window": in_window, "odds_event": odds_event, "match_confidence": match_confidence,
            "prices": prices, "candidates": candidates, "league": league_name,
        })
    st.session_state.stat_snapshots = new_snapshots

    matched = sum(1 for x in results if x["odds_event"])
    qualified = [x for x in results if x["in_window"] and x["has_stats"] and x["score"] >= min_screen]
    value_picks = [x for x in results if x["candidates"]]
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Live matches", total_matches)
    c2.metric("Odds matched", f"{matched}/{total_matches}")
    c3.metric("Screened", len(qualified))
    c4.metric("Value candidates", sum(len(x["candidates"]) for x in value_picks))

    st.divider()
    st.subheader("Potential value candidates")
    st.caption("Experimental Poisson proxy for goal totals only. These estimates are not calibrated or independently validated; treat every result as a research lead, not a bet instruction.")
    if not value_picks:
        st.info("No potential value candidates passed the current filters. This is a valid result — the scanner will not force a pick.")
    else:
        for item in sorted(value_picks, key=lambda x: x["candidates"][0]["ev"], reverse=True):
            best = item["candidates"][0]
            with st.container(border=True):
                left, mid, right = st.columns([3, 2, 2])
                left.markdown(f"**{item['home']} {item['hg']}–{item['ag']} {item['away']}**")
                left.caption(f"{item['league']} · {item['minute']}' · {item['pressure']}")
                mid.markdown(f"**{best['selection']} @ {best['odds']:.2f}**")
                mid.caption(f"Market: {best['market']}")
                right.metric("Experimental EV", f"{best['ev']*100:+.1f}%")
                st.caption(
                    f"Proxy probability: {best['model_probability']*100:.1f}% · "
                    f"Raw implied probability: {best['implied_probability']*100:.1f}% · "
                    f"Screen score: {item['score']}/100"
                )
                st.warning("Uncalibrated estimate: do not stake based on this signal alone.")

    st.divider()
    st.subheader("Live match scanner")
    table_rows = []
    for item in sorted(results, key=lambda x: (x["score"], x["minute"] or 0), reverse=True):
        if not item["in_window"]:
            status = "Outside minute filter"
        elif not item["has_stats"]:
            status = "Insufficient statistics"
        elif item["score"] >= min_screen:
            status = "Qualified for review"
        else:
            status = "Below screening threshold"
        h2h = [p for p in item["prices"] if p["market"] in ("h2h", "1x2", "match_winner")]
        h2h_text = " | ".join(f"{p['selection']} {p['odds']:.2f}" for p in h2h[:3]) or "—"
        table_rows.append({
            "Match": f"{item['home']} {item['hg']}-{item['ag']} {item['away']}",
            "League": item["league"] or "—",
            "Min": item["minute"] if item["minute"] is not None else "—",
            "SportyBet H2H": h2h_text,
            "Odds match": f"Yes ({item['match_confidence']*100:.0f}%)" if item["odds_event"] else "No",
            "Shots": int(item["totals"]["shots"]),
            "On target": int(item["totals"]["sot"]),
            "Corners": int(item["totals"]["corners"]),
            "Pressure": item["pressure"],
            "Score": item["score"],
            "Status": status,
        })
    st.dataframe(table_rows, use_container_width=True, hide_index=True)

    st.subheader("Match details and available SportyBet markets")
    for item in results:
        label = f"{item['home']} {item['hg']}-{item['ag']} {item['away']} · {item['minute'] if item['minute'] is not None else '?'}'"
        with st.expander(label):
            st.write(f"Screening score: {item['score']}/100")
            st.write("Reasons: " + (", ".join(item["reasons"]) if item["reasons"] else "No strong indicators"))
            st.write(f"Pressure change: {item['pressure']} · shots Δ {item['deltas']['shots']:+.0f}, SOT Δ {item['deltas']['sot']:+.0f}, corners Δ {item['deltas']['corners']:+.0f}")
            if item["prices"]:
                st.dataframe(item["prices"], use_container_width=True, hide_index=True)
            else:
                st.write("No matched SportyBet prices were supplied for this fixture.")

    st.caption("Data availability and market naming depend on your Sportmonks and OddsRelay plans/feeds. Always verify the live match, market, selection and odds in SportyBet before making any decision.")


live_dashboard()
