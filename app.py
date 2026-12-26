import math
import os
from typing import Any, Dict, List, Optional, Tuple

import requests
import streamlit as st

API_URL = "https://api.sportmonks.com/v3/football/livescores/inplay"
REQUEST_TIMEOUT = 25

st.set_page_config(page_title="LiveBet Scanner", page_icon="⚽", layout="wide")

st.title("⚽ LiveBet Scanner")
st.caption("Live match screening assistant • Use bookmaker odds you verify yourself")

with st.sidebar:
    st.header("Connection")
    st.write("Data provider: Sportmonks")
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

            rows.append({
                "Match": f"{home} {hg}-{ag} {away}",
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
        st.session_state.stat_snapshots = {
            str(f.get("id", "")): {
                key: collect_stats(f)["home"].get(key, 0) + collect_stats(f)["away"].get(key, 0)
                for key in ("shots", "shots_on_target", "corners")
            }
            for f in fixtures
        }
        st.dataframe(rows, use_container_width=True, hide_index=True)

        st.subheader("Shortlist, watchlist and smart signals")
        st.caption("Smart signals compare cumulative match statistics across 60-second refreshes. They indicate changes in activity only; they do not estimate goal probability or establish betting value.")
        st.caption(
            "QUALIFIED meets your current filters. NEAR QUALIFIER is within 10 score points "
            "of your threshold. WATCHLIST is within 20 points. These are screening labels, "
            "not probabilities or betting recommendations."
        )

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Qualified", len(qualified))
        m2.metric("Near qualifiers", len(near_qualifiers))
        m3.metric("Watchlist", len(watchlist))
        m4.metric("Passed", len(fixtures) - len(qualified) - len(near_qualifiers) - len(watchlist))

        def show_group(title: str, items: List[Tuple], empty_message: str) -> None:
            st.markdown(f"**{title}**")
            if not items:
                st.caption(empty_message)
                return
            for item in items:
                fixture, home, away, hg, ag, minute, stats, score, reasons, signal, signal_detail, deltas, has_previous = item
                minute_label = f"{minute}'" if minute is not None else "Minute unavailable"
                with st.expander(f"{home} {hg}-{ag} {away} • {minute_label} • Score {score}/100"):
                    st.write(
                        "Screening signals: "
                        + (", ".join(reasons) if reasons else "No strong signals.")
                    )
                    st.markdown(f"**Smart signal: {signal}** — {signal_detail}")
                    if has_previous:
                        st.caption(
                            f"Since last refresh: shots {deltas['shots']:+.0f}, "
                            f"shots on target {deltas['shots_on_target']:+.0f}, "
                            f"corners {deltas['corners']:+.0f}."
                        )
                    c1, c2, c3 = st.columns(3)
                    c1.metric("Shots", int(stats["home"].get("shots", 0) + stats["away"].get("shots", 0)))
                    c2.metric("Shots on target", int(stats["home"].get("shots_on_target", 0) + stats["away"].get("shots_on_target", 0)))
                    c3.metric("Corners", int(stats["home"].get("corners", 0) + stats["away"].get("corners", 0)))
                    st.caption(
                        "This is a statistical screening category only. Check current bookmaker "
                        "odds and market context separately; no bet is recommended automatically."
                    )

        show_group("Qualified", qualified, "No matches currently meet all your filters.")
        show_group("Near qualifiers", near_qualifiers, "No matches are within 10 points below your score threshold.")
        show_group("Watchlist", watchlist, "No matches are within 20 points below your score threshold.")
        if not qualified and not near_qualifiers and not watchlist:
            st.info("No matches currently have enough usable statistics to enter the shortlist. PASS is the sensible result; do not force a bet.")


render_live_scanner()

st.divider()
st.subheader("Two-selection odds calculator")
st.caption("Enter prices currently displayed by your bookmaker. The app does not invent or fetch odds.")
col1, col2 = st.columns(2)
with col1:
    odds1 = st.number_input("Selection 1 decimal odds", min_value=1.01, max_value=100.0, value=1.25, step=0.01)
    market1 = st.text_input("Selection 1 / market", placeholder="e.g. Over 0.5 goals")
with col2:
    odds2 = st.number_input("Selection 2 decimal odds", min_value=1.01, max_value=100.0, value=1.25, step=0.01)
    market2 = st.text_input("Selection 2 / market", placeholder="e.g. Over 0.5 goals")
combined = odds1 * odds2
st.metric("Combined odds", f"{combined:.2f}")
if 1.50 <= combined <= 2.00:
    st.success("Combined odds are within your target range.")
else:
    st.warning("Combined odds are outside your target range (1.50–2.00).")
st.caption("Combined odds alone do not make a bet safe or profitable. Verify both selections and consider whether each has genuine value.")

st.divider()
st.caption("LiveBet Scanner is an informational screening tool, not betting advice. Live data may be delayed, incomplete, or unavailable under your provider plan. Never stake money you cannot afford to lose.")
