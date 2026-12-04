
import math
import os
from datetime import datetime, timedelta
from pathlib import Path

import requests
from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS

# Project directories
BASE_DIR = Path(__file__).resolve().parent
FRONTEND_DIR = BASE_DIR.parent / "frontend"
from dotenv import load_dotenv
load_dotenv(BASE_DIR.parent / ".env")

# Initialize Flask
app = Flask(
    __name__,
    static_folder=str(FRONTEND_DIR),
    static_url_path=""
)

# Allow frontend to communicate with backend
CORS(app)

# Retrieve API key from environment
TICKETMASTER_API_KEY = os.getenv("TICKETMASTER_API_KEY")

# Ticketmaster API endpoint
TICKETMASTER_URL = "https://app.ticketmaster.com/discovery/v2/events.json"


# Serve frontend homepage
@app.route("/", methods=["GET"])
def home():
    return send_from_directory(FRONTEND_DIR, "index.html")


# Retrieve events from Ticketmaster
@app.route("/api/events", methods=["GET"])
def get_events():

    # Verify API key exists
    if not TICKETMASTER_API_KEY:
        return jsonify({"error": "API key not configured"}), 500

    # Get search parameters from frontend
    city = request.args.get("city", "").strip()
    event_type = request.args.get("type", "all")

    # Require a city
    if not city:
        return jsonify({"error": "Please enter a city"}), 400

    # Ticketmaster request parameters
    params = {
        "apikey": TICKETMASTER_API_KEY,
        "city": city,
        "size": 20,
        "sort": "date,asc"
    }

    # Map frontend categories to Ticketmaster classifications
    categories = {
        "concerts": "Music",
        "sports": "Sports",
        "arts": "Arts & Theatre"
    }

    if event_type in categories:
        params["classificationName"] = categories[event_type]

    try:
        # Request events from Ticketmaster
        response = requests.get(
            TICKETMASTER_URL,
            params=params,
            timeout=10
        )

        response.raise_for_status()

        # Convert response to JSON
        data = response.json()

        # Extract event list
        events = data.get("_embedded", {}).get("events", [])

        # Return events to frontend
        return jsonify(events)

    except requests.exceptions.RequestException as error:
        print(f"Ticketmaster API error: {error}")

        return jsonify({
            "error": "Failed to retrieve events"
        }), 502


# ---------------- SCHEDULE OPTIMIZER ----------------

def _haversine_miles(lat1, lon1, lat2, lon2):
    """Calculate distance in miles between two lat/lon pairs."""
    if None in (lat1, lon1, lat2, lon2):
        return None
    r = 3958.8
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return round(2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a)), 1)


def _parse_start_minutes(time_str):
    """Convert 'HH:MM:SS' or 'HH:MM' into minutes since midnight. Returns None if missing."""
    if not time_str:
        return None
    parts = time_str.split(":")
    try:
        return int(parts[0]) * 60 + int(parts[1])
    except (ValueError, IndexError):
        return None


def _sort_events_chronologically(events):
    """Sort events by date, then start time, then venue proximity."""
    def sort_key(ev):
        date_val = ev.get("date") or "9999-12-31"
        mins = _parse_start_minutes(ev.get("time"))
        time_val = mins if mins is not None else 9999
        return (date_val, time_val, ev.get("name", ""))

    ordered = sorted(events, key=sort_key)

    # Order untimed events on the same day by nearest-neighbor venue distance
    i = 0
    while i < len(ordered):
        j = i + 1
        while (
            j < len(ordered)
            and ordered[j].get("date") == ordered[i].get("date")
            and _parse_start_minutes(ordered[j].get("time")) is None
            and _parse_start_minutes(ordered[i].get("time")) is None
        ):
            j += 1

        if j - i > 2:
            cluster = ordered[i:j]
            sorted_cluster = [cluster.pop(0)]
            while cluster:
                last = sorted_cluster[-1]
                cluster.sort(
                    key=lambda candidate: _haversine_miles(
                        last.get("lat"), last.get("lon"),
                        candidate.get("lat"), candidate.get("lon")
                    ) or 9999.0
                )
                sorted_cluster.append(cluster.pop(0))
            ordered[i:j] = sorted_cluster
        i = j

    return ordered


def _build_paced_schedule(events, min_gap_minutes, max_per_day, mode_id, label, description):
    """
    Build a schedule option using greedy day-slot assignment:
    - Keeps fixed Ticketmaster event dates when they satisfy pacing rules.
    - Suggests shifted day slots when events violate max_per_day or min_gap_minutes.
    """
    ordered = _sort_events_chronologically(events)
    if not ordered:
        return {
            "id": mode_id,
            "label": label,
            "description": description,
            "days": [],
            "orderedEventIds": [],
            "warnings": []
        }

    base_date_str = next((e["date"] for e in ordered if e.get("date")), datetime.utcnow().strftime("%Y-%m-%d"))

    day_buckets = {}
    warnings = []

    for ev in ordered:
        target_date_str = ev.get("date") or base_date_str
        ev_mins = _parse_start_minutes(ev.get("time"))

        candidate_date = datetime.strptime(target_date_str, "%Y-%m-%d").date()
        placed = False

        for _ in range(30):
            cand_str = candidate_date.strftime("%Y-%m-%d")
            bucket = day_buckets.get(cand_str, [])

            if len(bucket) < max_per_day:
                has_gap_conflict = False
                if ev_mins is not None:
                    for existing in bucket:
                        ex_mins = _parse_start_minutes(existing.get("time"))
                        if ex_mins is not None and abs(ev_mins - ex_mins) < min_gap_minutes:
                            has_gap_conflict = True
                            break

                if not has_gap_conflict or mode_id == "packed":
                    if has_gap_conflict and mode_id == "packed":
                        warnings.append(
                            f"Tight turnaround on {cand_str}: '{ev.get('name')}' starts less than "
                            f"{min_gap_minutes // 60}h after another event."
                        )

                    dist_from_prev = None
                    if bucket:
                        prev = bucket[-1]
                        dist_from_prev = _haversine_miles(
                            prev.get("lat"), prev.get("lon"),
                            ev.get("lat"), ev.get("lon")
                        )

                    scheduled_item = {
                        **ev,
                        "scheduledDate": cand_str,
                        "dateShifted": cand_str != target_date_str,
                        "distanceFromPrevMiles": dist_from_prev
                    }
                    day_buckets.setdefault(cand_str, []).append(scheduled_item)
                    placed = True
                    break

            candidate_date += timedelta(days=1)

        if not placed:
            day_buckets.setdefault(target_date_str, []).append({
                **ev,
                "scheduledDate": target_date_str,
                "dateShifted": False,
                "distanceFromPrevMiles": None
            })

    sorted_dates = sorted(day_buckets.keys())
    days = []
    ordered_ids = []
    shifted_count = 0

    for idx, d_str in enumerate(sorted_dates, start=1):
        items = day_buckets[d_str]
        for item in items:
            ordered_ids.append(item["id"])
            if item.get("dateShifted"):
                shifted_count += 1
        days.append({
            "dayNumber": idx,
            "date": d_str,
            "events": items
        })

    if shifted_count > 0:
        warnings.append(
            f"{shifted_count} event(s) moved to adjacent days to keep your {label.lower()} pace."
        )

    return {
        "id": mode_id,
        "label": label,
        "description": description,
        "days": days,
        "orderedEventIds": ordered_ids,
        "warnings": warnings
    }


@app.route("/api/optimize", methods=["POST"])
def optimize_itinerary():
    payload = request.get_json(silent=True) or {}
    events = payload.get("events", [])

    if not isinstance(events, list) or len(events) == 0:
        return jsonify({"error": "No events provided to optimize"}), 400

    options = [
        _build_paced_schedule(
            events=events,
            min_gap_minutes=120,
            max_per_day=4,
            mode_id="packed",
            label="Back-to-Back",
            description="Maximum events per day with tight turnarounds and nearest-venue ordering."
        ),
        _build_paced_schedule(
            events=events,
            min_gap_minutes=240,
            max_per_day=2,
            mode_id="balanced",
            label="Spread Out",
            description="Up to 2 events per day with at least a 4-hour break for meals and transit."
        ),
        _build_paced_schedule(
            events=events,
            min_gap_minutes=720,
            max_per_day=1,
            mode_id="relaxed",
            label="Really Spread Out",
            description="One marquee event per day for a slow, stress-free itinerary."
        )
    ]

    return jsonify({"options": options})

# Start Flask server
if __name__ == "__main__":
    app.run(
        host="127.0.0.1",
        port=5001,
        debug=True
    )
