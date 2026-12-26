import math
import os
import re
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple

import requests
import streamlit as st

API_URL = "https://api.sportmonks.com/v3/football/livescores/inplay"
REQUEST_TIMEOUT = 25

st.set_page_config(page_title="LiveBet Scanner", page_icon="⚽", layout="wide")

st.title("⚽ LiveBet Scanner")
st.caption("Live match screening assistant • Automatic Sportmonks stats + SportyBet odds feed")

with st.sidebar:
    st.header("Connection")
    st.write("Match data: Sportmonks")
    st.write("Odds data: OddsRelay → SportyBet Nigeria")
    st.caption("Your API token is read from Streamlit Secrets and is never displayed.")
    refresh = st.button("Refresh live matches", type="primary", use_container_width=True)
    st.divider()
    st.header("Screening settings")
    min_minute = st.slider("Minimum match minute", 1, 80, 15)
    max_minute = st.slider("Maximum match minute", 20, 90, 75)
    min_score = st.slider("Minimum screening score", 0, 100, 55)
    st.caption("A screening score is a heuristic, not a probability or guarantee.")

def safe_int(value: Any, default: Optional[int] = None) -> Optional[int]:
    try:
        if value is None or value == "":
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default

def get_token() -> Optional[str]:
    try:
        token = st.secrets.get("SPORTMONKS_API_TOKEN")
    except Exception:
        token = None
    if not token:
        token = os.environ.get("SPORTMONKS_API_TOKEN")
    return str(token).strip() if token else None

def fetch_live_fixtures(token: str) -> List[Dict[str, Any]]:
    headers = {"Authorization": token, "Accept": "application/json"}
    params = {
        "include": "participants;scores;state;statistics.type;events.type",
    }
    response = requests.get(API_URL, headers=headers, params=params, timeout=REQUEST_TIMEOUT)
    if response.status_code == 401:
        raise RuntimeError("Sportmonks rejected the token (401). Check the token in Streamlit Secrets.")
    if response.status_code == 403:
        raise RuntimeError("Sportmonks returned 403. Your plan may not include this endpoint or data.")
    if response.status_code == 429:
        raise RuntimeError("Sportmonks rate limit reached (429). Wait before refreshing.")
    response.raise_for_status()
    payload = response.json()
    if isinstance(payload, dict):
        return payload.get("data") or []
    return []

ODDSRELAY_URL = "https://api.oddsrelay.io/v2/odds/raw"

def get_oddsrelay_key() -> Optional[str]:
    try:
        value = st.secrets.get("ODDSRELAY_API_KEY")
    except Exception:
        value = None
    if not value:
        value = os.environ.get("ODDSRELAY_API_KEY")
    return str(value).strip() if value else None

def fetch_sportybet_inplay(key: str) -> List[Dict[str, Any]]:
    # Nigeria raw feed; restrict to SportyBet and live football.
    params = {
        "region": "ng",
        "sports": "soccer",
        "bookmakers": "sportybet_ng",
        "inPlay": "only",
        "limit": 250,
    }
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json", "Accept-Encoding": "gzip"}
    response = requests.get(ODDSRELAY_URL, headers=headers, params=params, timeout=REQUEST_TIMEOUT)
    if response.status_code == 401:
        raise RuntimeError("OddsRelay rejected the key (401). Check ODDSRELAY_API_KEY in Streamlit Secrets.")
    if response.status_code == 402:
        raise RuntimeError("OddsRelay token balance is insufficient. Check your plan or remaining tokens.")
    if response.status_code == 403:
        raise RuntimeError("OddsRelay denied access (403). Check that your key includes Nigeria raw odds and SportyBet.")
    if response.status_code == 429:
        raise RuntimeError("OddsRelay rate limit reached (429). The app will retry on the next refresh.")
    response.raise_for_status()
    payload = response.json()
    return payload.get("data", []) if isinstance(payload, dict) else []

def norm_team(name: str) -> str:
    name = str(name or "").lower()
    name = re.sub(r"\b(fc|sc|afc|cf|club)\b", " ", name)
    return re.sub(r"[^a-z0-9]", "", name)

def match_odds_event(home: str, away: str, odds_events: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    h, a = norm_team(home), norm_team(away)
    best, best_score = None, 0.0
    for event in odds_events:
        oh, oa = norm_team(event.get("home_team", "")), norm_team(event.get("away_team", ""))
        direct = (SequenceMatcher(None, h, oh).ratio() + SequenceMatcher(None, a, oa).ratio()) / 2
        reverse = (SequenceMatcher(None, h, oa).ratio() + SequenceMatcher(None, a, oh).ratio()) / 2
        score = max(direct, reverse)
        if score > best_score:
            best, best_score = event, score
    return best if best_score >= 0.78 else None

def extract_sportybet_prices(event: Dict[str, Any]) -> List[Dict[str, Any]]:
    prices = []
    for bookmaker in event.get("bookmakers", []) or []:
        if bookmaker.get("key") != "sportybet_ng":
            continue
        for market in bookmaker.get("markets", []) or []:
            market_key = market.get("key", "")
            for outcome in market.get("outcomes", []) or []:
                price = outcome.get("price")
                try:
                    price = float(price)
                except (TypeError, ValueError):
                    continue
                if price > 1.0:
                    prices.append({
                        "market": market_key,
                        "selection": outcome.get("name") or outcome.get("side") or "Unknown",
                        "odds": price,
                        "point": outcome.get("point"),
                        "updated": market.get("last_update") or bookmaker.get("last_update"),
                    })
    return prices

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

def team_names(fixture: Dict[str, Any]) -> Tuple[str, str, Dict[str, Any]]:
    participants = relation_list(fixture.get("participants"))
    home = away = "Unknown"
    by_id = {}
    for p in participants:
        name = p.get("name") or p.get("short_code") or "Unknown"
        by_id[str(p.get("id"))] = name
        meta = p.get("meta") or {}
        loc = str(meta.get("location", "")).lower()
        if loc == "home":
            home = name
        elif loc == "away":
            away = name
    if home == "Unknown" and participants:
        home = participants[0].get("name", "Unknown")
    if away == "Unknown" and len(participants) > 1:
        away = participants[1].get("name", "Unknown")
    return home, away, by_id

def current_score(fixture: Dict[str, Any], by_id: Dict[str, Any]) -> Tuple[int, int]:
    home_goals = away_goals = 0
    scores = relation_list(fixture.get("scores"))
    for item in scores:
        description = str(item.get("description") or item.get("type") or "").lower()
        if description and not any(k in description for k in ("current", "live", "2nd half", "1st half")):
            continue
        score = item.get("score") if isinstance(item.get("score"), dict) else {}
        goals = safe_int(score.get("goals"), safe_int(item.get("goals"), None))
        participant = score.get("participant") or item.get("participant")
        if isinstance(participant, dict):
            participant = participant.get("id") or participant.get("name")
        if goals is None:
            continue
        name = by_id.get(str(participant), str(participant)).lower()
        if participant is not None and name:
            # Participant metadata is not always included in score rows.
            if any(p.get("name", "").lower() == name for p in relation_list(fixture.get("participants"))[:1]):
                home_goals = goals
            else:
                away_goals = goals
    # Fallback to aggregate score structures where possible.
    if not scores:
        for item in relation_list(fixture.get("scores")):
            score = item.get("score") or {}
            side = str(score.get("participant") or item.get("participant") or "").lower()
            goals = safe_int(score.get("goals"), 0) or 0
            if "home" in side:
                home_goals = goals
            elif "away" in side:
                away_goals = goals
    return home_goals, away_goals

def match_minute(fixture: Dict[str, Any]) -> Optional[int]:
    candidates = [fixture.get("minute"), fixture.get("time")]
    state = fixture.get("state")
    if isinstance(state, dict):
        candidates.extend([state.get("minute"), state.get("elapsed"), state.get("time")])
    for value in candidates:
        if isinstance(value, dict):
            value = value.get("minute") or value.get("elapsed") or value.get("current")
        minute = safe_int(value)
        if minute is not None and 0 <= minute <= 130:
            return minute
    events = relation_list(fixture.get("events"))
    mins = []
    for event in events:
        value = event.get("minute") or event.get("time")
        if isinstance(value, dict):
            value = value.get("minute")
        m = safe_int(value)
        if m is not None:
            mins.append(m)
    return max(mins) if mins else None

def stat_value(stat: Dict[str, Any]) -> Optional[float]:
    value = stat.get("value")
    if value is None:
        value = stat.get("data")
    if isinstance(value, dict):
        value = value.get("value") or value.get("total") or value.get("display")
    try:
        if value is None:
            return None
        return float(str(value).replace("%", "").replace(",", "."))
    except (TypeError, ValueError):
        return None

def collect_stats(fixture: Dict[str, Any]) -> Dict[str, Dict[str, float]]:
    result = {"home": {}, "away": {}}
    participants = relation_list(fixture.get("participants"))
    side_by_id = {}
    for p in participants:
        side = str((p.get("meta") or {}).get("location", "")).lower()
        if side in ("home", "away"):
            side_by_id[str(p.get("id"))] = side
    for stat in relation_list(fixture.get("statistics")):
        participant_id = stat.get("participant_id")
        side = side_by_id.get(str(participant_id))
        if not side:
            continue
        typ = stat.get("type") if isinstance(stat.get("type"), dict) else {}
        name = str(typ.get("name") or stat.get("name") or "").lower()
        value = stat_value(stat)
        if value is None:
            continue
        if "shot" in name and ("on target" in name or "on-target" in name):
            key = "shots_on_target"
        elif "shot" in name:
            key = "shots"
        elif "corner" in name:
            key = "corners"
        elif "possession" in name:
            key = "possession"
        elif "dangerous attack" in name:
            key = "dangerous_attacks"
        else:
            continue
        result[side][key] = value
    return result

def screening_score(minute: Optional[int], stats: Dict[str, Dict[str, float]], home_goals: int, away_goals: int) -> Tuple[int, List[str]]:
    reasons = []
    home, away = stats["home"], stats["away"]
    total_shots = home.get("shots", 0) + away.get("shots", 0)
    total_sot = home.get("shots_on_target", 0) + away.get("shots_on_target", 0)
    total_corners = home.get("corners", 0) + away.get("corners", 0)
    score = 0
    if total_shots >= 12:
        score += 25; reasons.append(f"High shot volume ({total_shots:.0f})")
    elif total_shots >= 8:
        score += 15; reasons.append(f"Moderate shot volume ({total_shots:.0f})")
    if total_sot >= 4:
        score += 30; reasons.append(f"Shots on target ({total_sot:.0f})")
    elif total_sot >= 2:
        score += 15; reasons.append(f"Some shots on target ({total_sot:.0f})")
    if total_corners >= 6:
        score += 15; reasons.append(f"Corner activity ({total_corners:.0f})")
    elif total_corners >= 3:
        score += 8; reasons.append(f"Some corners ({total_corners:.0f})")
    if minute is not None and 25 <= minute <= 75:
        score += 10; reasons.append("Within the selected live-match window")
    if abs(home_goals - away_goals) <= 1:
        score += 10; reasons.append("Close scoreline")
    return min(score, 100), reasons

def fixture_label(fixture: Dict[str, Any]) -> str:
    league = fixture.get("league") or {}
    league_name = league.get("name") if isinstance(league, dict) else ""
    return f"{league_name} • Fixture {fixture.get('id', '')}" if league_name else f"Fixture {fixture.get('id', '')}"

token = get_token()
if not token:
    st.warning("Sportmonks token is not configured yet. Add it in Streamlit Cloud → your app → Settings → Secrets.")
    st.code('SPORTMONKS_API_TOKEN = "paste_your_new_token_here"', language="toml")
    st.info("Do not put the token in GitHub or share it in chat.")
    st.stop()

@st.fragment(run_every="60s")
def render_live_scanner():
    # This fragment refreshes only the live-match area every 60 seconds.
    # One Sportmonks request is made per refresh cycle.
    with st.spinner("Updating live fixtures from Sportmonks..."):
        try:
            st.session_state.fixtures = fetch_live_fixtures(token)
            st.session_state.fetch_error = None
            odds_key = get_oddsrelay_key()
            if odds_key:
                try:
                    st.session_state.sportybet_odds = fetch_sportybet_inplay(odds_key)
                    st.session_state.odds_error = None
                    st.session_state.odds_refresh = __import__("datetime").datetime.now().astimezone().strftime("%H:%M:%S")
                except Exception as odds_exc:
                    st.session_state.odds_error = str(odds_exc)
                    st.session_state.sportybet_odds = st.session_state.get("sportybet_odds", [])
            else:
                st.session_state.odds_error = "Add ODDSRELAY_API_KEY in Streamlit Cloud → Settings → Secrets."
                st.session_state.sportybet_odds = []
            st.session_state.last_refresh = __import__("datetime").datetime.now().astimezone().strftime("%H:%M:%S")
        except Exception as exc:
            st.session_state.fetch_error = str(exc)
            if "fixtures" not in st.session_state:
                st.session_state.fixtures = []

    if st.session_state.get("fetch_error"):
        st.error(st.session_state.fetch_error)
        st.caption("If the endpoint is not included in your Sportmonks plan, the app cannot retrieve live fixtures from it.")
        st.stop()

    fixtures = st.session_state.fixtures or []
    st.caption(f"Auto-refresh: every 60 seconds • Last update: {st.session_state.get('last_refresh', 'not yet updated')}")
    st.subheader(f"Live fixtures ({len(fixtures)})")
    if not fixtures:
        st.info("Sportmonks returned no in-play fixtures right now. Try refreshing during a live match.")
    else:
        rows = []
        analysed = []
        qualified = []
        near_qualifiers = []
        watchlist = []

        for fixture in fixtures:
            home, away, by_id = team_names(fixture)
            hg, ag = current_score(fixture, by_id)
            minute = match_minute(fixture)
            stats = collect_stats(fixture)
            score, reasons = screening_score(minute, stats, hg, ag)

            # Compare this refresh with the previous snapshot for the same fixture.
            fixture_id = str(fixture.get("id", f"{home}-{away}"))
            current_totals = {
                key: stats["home"].get(key, 0) + stats["away"].get(key, 0)
                for key in ("shots", "shots_on_target", "corners")
            }
            previous_snapshots = st.session_state.get("stat_snapshots", {})
            previous = previous_snapshots.get(fixture_id)
            deltas = {
                key: current_totals[key] - previous.get(key, current_totals[key])
                for key in current_totals
            } if previous else {key: 0 for key in current_totals}
            if not previous:
                signal = "NEW BASELINE"
                signal_detail = "Waiting for the next refresh to measure changes."
            elif not any(k in stats[side] for side in ("home", "away") for k in current_totals):
                signal = "INSUFFICIENT DATA"
                signal_detail = "The provider has not supplied usable attacking statistics."
            else:
                activity = deltas["shots"] + (2 * deltas["shots_on_target"]) + deltas["corners"]
                if activity >= 3 or deltas["shots_on_target"] >= 1:
                    signal = "RISING PRESSURE"
                    signal_detail = "Attacking statistics increased since the previous refresh."
                elif activity <= 0:
                    signal = "LOW / NO INCREASE"
                    signal_detail = "No increase in the tracked attacking statistics."
                else:
                    signal = "SOME INCREASE"
                    signal_detail = "A small increase in tracked attacking statistics."

            has_stats = any(
                stats[side].get(key) is not None
                for side in ("home", "away")
                for key in ("shots", "shots_on_target", "corners")
            )
            in_window = minute is not None and min_minute <= minute <= max_minute

            # Keep the original qualification rule unchanged.
            item = (fixture, home, away, hg, ag, minute, stats, score, reasons, signal, signal_detail, deltas, previous is not None)
            analysed.append(item)

            if in_window and has_stats and score >= min_score:
                status = "QUALIFIED"
                qualified.append(item)
            elif in_window and has_stats and score >= max(0, min_score - 10):
                status = "NEAR QUALIFIER"
                near_qualifiers.append(item)
            elif in_window and has_stats and score >= max(0, min_score - 20):
                status = "WATCHLIST"
                watchlist.append(item)
            elif not has_stats:
                status = "PASS — insufficient stats"
            elif not in_window:
                status = "PASS — outside minute window"
            else:
                status = "PASS"

            odds_event = match_odds_event(home, away, st.session_state.get("sportybet_odds", []))
            sporty_prices = extract_sportybet_prices(odds_event) if odds_event else []
            h2h_prices = [x for x in sporty_prices if x["market"] == "h2h"]
            h2h_text = " | ".join(f"{x['selection']}: {x['odds']:.2f}" for x in h2h_prices[:3]) if h2h_prices else ("No matched prices" if not odds_event else "No H2H price")

            rows.append({
                "Match": f"{home} {hg}-{ag} {away}",
                "SportyBet H2H": h2h_text,
                "Odds match": "Matched" if odds_event else "Not matched",
                "Minute": f"{minute}'" if minute is not None else "Not supplied",
                "Screen score": score,
                "Shots": int(stats["home"].get("shots", 0) + stats["away"].get("shots", 0)),
                "On target": int(stats["home"].get("shots_on_target", 0) + stats["away"].get("shots_on_target", 0)),
                "Corners": int(current_totals["corners"]),
                "Shots Δ": f"{deltas['shots']:+.0f}" if previous else "—",
                "SOT Δ": f"{deltas['shots_on_target']:+.0f}" if previous else "—",
                "Corners Δ": f"{deltas['corners']:+.0f}" if previous else "—",
                "Smart signal": signal,
                "Status": status,
            })

        # Keep only current live fixtures so ended/disappeared matches do not linger.
        st.session_state.stat_snap
