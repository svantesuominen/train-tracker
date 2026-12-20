#!/usr/bin/env python3
"""Live terminal tracker for Finnish passenger trains (Fintraffic Digitraffic open data).

Usage:
    python3 train_tracker.py                 # asks for train number, origin and destination
    python3 train_tracker.py 63 PSL KAJ      # arguments skip the questions

Always tracks the train that is running now: today's departure, or yesterday's
if that one is still on the move (overnight trains). Quit with Ctrl+C.
"""
import gzip
import json
import shutil
import ssl
import subprocess
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Helsinki")
BASE = "https://rata.digitraffic.fi/api/v1"
USER_AGENT = "train-tracker/1.0"
INTERVAL = 5        # seconds between location updates
TT_REFRESH = 30     # seconds between timetable / estimate refreshes
WIDTH = 60          # progress bar width
# Train units are drawn as 6-character blocks, rear on the left and the front
# (composition location 1) on the right, followed by a white " -->" arrow.
WAGON_ART = "[_VR_]"
CATERING_ART = "[CAFE]"
DEFAULT_UNITS = [("wagon", None)] * 3   # used when no composition data is available
FAST_KMH = 120      # speeds above this are shown in green

# ANSI colours, switched off when output is not a terminal or NO_COLOR is set
USE_COLOR = sys.stdout.isatty() and "NO_COLOR" not in os.environ
GREEN = "\033[32m" if USE_COLOR else ""
BROWN = "\033[38;5;130m" if USE_COLOR else ""
RESET = "\033[0m" if USE_COLOR else ""
# VR livery: white body (255), bright VR green (70 = #5faf00) for stripes and logo
TRAIN_FG = "\033[38;5;70;48;5;255m" if USE_COLOR else ""
TRAIN_LOGO = "\033[1;38;5;70;48;5;255m" if USE_COLOR else ""
TRAIN_LOCO = "\033[1;97;48;5;70m" if USE_COLOR else ""      # white on VR green
NOSE_FG = "\033[97m" if USE_COLOR else ""                  # white arrow, no background
TRAIN_CAFE = "\033[1;38;5;130;48;5;255m" if USE_COLOR else ""  # brown on white


# --- HTTP and helpers ------------------------------------------------------
_USE_CURL = False   # switched on if Python's own HTTPS fails (e.g. missing certificates)


def _get_urllib(url):
    req = urllib.request.Request(
        url, headers={"Digitraffic-User": USER_AGENT, "Accept-Encoding": "gzip"}
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        data = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            data = gzip.decompress(data)
    return data


def _get_curl(url):
    out = subprocess.run(
        ["curl", "-sSf", "--compressed", "--max-time", "15",
         "-H", f"Digitraffic-User: {USER_AGENT}", url],
        capture_output=True, check=False,
    )
    if out.returncode != 0:
        raise RuntimeError(f"curl failed: {out.stderr.decode(errors='replace').strip()}")
    return out.stdout


def get(path):
    """GET a Digitraffic path as JSON. Falls back to the system curl when Python's
    HTTPS stack fails, which is common with python.org builds on macOS."""
    global _USE_CURL
    url = BASE + path
    if not _USE_CURL:
        try:
            return json.loads(_get_urllib(url))
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, ssl.SSLError, OSError):
            if not shutil.which("curl"):
                raise
            _USE_CURL = True
    return json.loads(_get_curl(url))


def haversine(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def parse_ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def clock(dt):
    return dt.astimezone(TZ).strftime("%H:%M") if dt else "?"


def duration(seconds):
    if seconds is None:
        return "?"
    seconds = max(0, int(seconds))
    h, m = divmod(seconds // 60, 60)
    return f"{h} h {m:02d} min" if h else f"{m} min"


def best_time(row):
    return parse_ts(row.get("actualTime") or row.get("liveEstimateTime") or row.get("scheduledTime"))


# --- Stations and route geometry -------------------------------------------
STATIONS = {}


def load_stations():
    STATIONS.update({
        s["stationShortCode"]: (s["latitude"], s["longitude"], s["stationName"])
        for s in get("/metadata/stations")
    })


def load_cause_names():
    """Delay cause codes -> Finnish description (newest validFrom wins)."""
    names = {}
    for path, code_key, name_key in (
        ("/metadata/cause-category-codes", "categoryCode", "categoryName"),
        ("/metadata/detailed-cause-category-codes", "detailedCategoryCode", "detailedCategoryName"),
        ("/metadata/third-cause-category-codes", "thirdCategoryCode", "thirdCategoryName"),
    ):
        try:
            entries = sorted(get(path), key=lambda e: e.get("validFrom", ""))
        except Exception:
            continue
        for e in entries:
            if e.get(code_key):
                names[e[code_key]] = e.get(name_key, e[code_key])
    return names


CAUSE_NAMES = {}


def delay_causes(rows, upto):
    """Unique delay causes reported on rows up to index `upto`, newest first."""
    seen, result = set(), []
    for r in reversed(rows[: upto + 1]):
        for c in r.get("causes", []):
            code = (c.get("thirdCategoryCode") or c.get("detailedCategoryCode")
                    or c.get("categoryCode"))
            if code and code not in seen:
                seen.add(code)
                where = STATIONS.get(r["stationShortCode"], (0, 0, r["stationShortCode"]))[2]
                result.append(f"{CAUSE_NAMES.get(code, code)} ({where})")
    return result


def build_route(rows):
    """Route = every station in the timetable in order, including the ones the
    train passes without stopping, so the polyline follows the track closely."""
    route, row_idx = [], []
    for r in rows:
        code = r["stationShortCode"]
        if code in STATIONS and (not route or route[-1] != code):
            route.append(code)
        row_idx.append(len(route) - 1)
    pts = [STATIONS[c][:2] for c in route]
    cum = [0.0]
    for a, b in zip(pts, pts[1:]):
        cum.append(cum[-1] + haversine(a, b))
    return route, row_idx, pts, cum


def project(p, pts, cum, start, window=40):
    """Project a GPS point onto the route polyline. Returns (offset_km, km_from_route_start)."""
    lat0 = math.radians(p[0])

    def xy(q):
        return (math.radians(q[1]) * math.cos(lat0) * 6371.0, math.radians(q[0]) * 6371.0)

    P = xy(p)
    best = None
    for i in range(max(0, start), min(len(pts) - 1, start + window)):
        A, B = xy(pts[i]), xy(pts[i + 1])
        dx, dy = B[0] - A[0], B[1] - A[1]
        L2 = dx * dx + dy * dy
        t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((P[0] - A[0]) * dx + (P[1] - A[1]) * dy) / L2))
        d = math.hypot(P[0] - (A[0] + t * dx), P[1] - (A[1] + t * dy))
        if best is None or d < best[0]:
            best = (d, cum[i] + t * (cum[i + 1] - cum[i]))
    return best


def current_section(composition, route, route_pos):
    """The composition journey section the train is on now (or None)."""
    if not composition:
        return None
    sections = composition.get("journeySections", [])
    for sec in sections:
        b = sec["beginTimeTableRow"]["stationShortCode"]
        e = sec["endTimeTableRow"]["stationShortCode"]
        if b in route and e in route and route.index(b) <= route_pos < route.index(e):
            return sec
    if sections:
        return sections[-1] if route_pos > 0 else sections[0]
    return None


def composition_units(section):
    """Units of a journey section, front (location 1) first.
    Returns a list of (kind, label) with kind in loco / wagon / catering."""
    if not section:
        return DEFAULT_UNITS
    units = [(l["location"], "loco", l.get("locomotiveType", "LOK")) for l in section.get("locomotives", [])]
    units += [(w["location"], "catering" if w.get("catering") else "wagon", None)
              for w in section.get("wagons", [])]
    units.sort(key=lambda u: u[0])
    return [(kind, label) for _, kind, label in units] or DEFAULT_UNITS


def train_cells(units):
    """Cells (char, colour) for the train, rear first, nose last."""
    cells = []
    for n, (kind, label) in enumerate(reversed(units)):
        if n:
            cells.append(("-", ""))
        if kind == "loco":
            text = f"[{(label or 'LOK')[:4]:=>4}]"
            cells += [(c, TRAIN_LOCO) for c in text]
        elif kind == "catering":
            cells += [(c, TRAIN_CAFE if c.isalpha() else TRAIN_FG) for c in CATERING_ART]
        else:
            cells += [(c, TRAIN_LOGO if c in "VR" else TRAIN_FG) for c in WAGON_ART]
    cells.append((" ", ""))
    cells += [(c, NOSE_FG) for c in "-->"]
    return cells


def progress_bar(frac, stop_fracs, origin, dest, units=DEFAULT_UNITS):
    frac = max(0.0, min(1.0, frac))
    pos = round(frac * (WIDTH - 1))
    track = ["=" if i < pos else "-" for i in range(WIDTH)]
    for f in stop_fracs:
        j = round(f * (WIDTH - 1))
        if 0 <= j < WIDTH:
            track[j] = "o" if j < pos else "|"
    all_cells = train_cells(units)
    lead = len(origin) + 1 + pos + 1          # columns available up to the nose
    cells = all_cells[-lead:] if len(all_cells) > lead else all_cells
    pad = " " * (lead - len(cells))
    art = "".join(f"{style}{ch}{RESET}" if style else ch for ch, style in cells)
    travelled = "".join(track[:pos])
    remaining = "".join(track[pos:])
    return (f"{pad}{art}\n"
            f"{origin} {GREEN}{travelled}{RESET}{BROWN}{remaining}{RESET} {dest}")


# --- Setup -----------------------------------------------------------------
def find_current_train(number):
    """Today's departure, or yesterday's if it is still running (overnight trains)."""
    today = datetime.now(TZ).date()
    found = []
    for d in (today, today - timedelta(days=1)):
        try:
            data = get(f"/trains/{d.isoformat()}/{number}")
        except Exception:
            data = None
        if data:
            found.append(data[0])
    running = [t for t in found if t.get("runningCurrently")]
    if running:
        return running[0]
    return found[0] if found else None


def resolve_station(text, route):
    """Accepts a station code (KAJ) or the start of a station name (Kajaani, kaj, pasila)."""
    t = text.strip().lower()
    for c in route:
        if c.lower() == t:
            return c
    hits = [c for c in route if STATIONS[c][2].lower().replace(" asema", "").startswith(t)]
    return hits[0] if hits else None


def setup():
    args = [a for a in sys.argv[1:] if a != "--debug"]
    while True:
        raw = args[0] if args else input("Train number (e.g. 63): ")
        number = "".join(ch for ch in raw if ch.isdigit())
        train = find_current_train(number) if number else None
        if train:
            break
        print(f"No train {raw.strip()} found for today or a still-running one from yesterday. Try again.\n")
        args = []

    rows = train["timeTableRows"]
    route, _, _, _ = build_route(rows)
    stops = []
    for r in rows:
        c = r["stationShortCode"]
        if r.get("commercialStop") and c in STATIONS and c not in stops:
            stops.append(c)

    print(f"\n{train['trainType']} {number} ({train['departureDate']}) stops at:")
    for c in stops:
        r = next(x for x in rows if x["stationShortCode"] == c)
        print(f"  {c:<5} {STATIONS[c][2]:<22} {clock(best_time(r))}")
    print("Type a station code (PSL) or name (Pasila). Enter = default.\n")

    def pick(prompt, default, given):
        while True:
            val = given if given else (input(f"{prompt} [{default}]: ").strip() or default)
            code = resolve_station(val, route)
            if code:
                return code
            print(f"  '{val}' is not on this train's route.")
            given = None

    origin = pick("From", stops[0], args[1] if len(args) > 1 else None)
    dest = pick("To", stops[-1], args[2] if len(args) > 2 else None)
    if route.index(origin) >= route.index(dest):
        print("Origin must come before destination, swapping them.")
        origin, dest = dest, origin
    return number, train["departureDate"], origin, dest


# --- Main loop -------------------------------------------------------------
def main():
    number, date, origin, dest = setup()
    rows, last_tt, train = None, 0.0, None

    while True:
        loop_start = time.time()
        out = []
        try:
            if rows is None or loop_start - last_tt > TT_REFRESH:
                data = get(f"/trains/{date}/{number}")
                if not data:
                    raise RuntimeError(f"Train {number} not found for {date}")
                train = data[0]
                rows = train["timeTableRows"]
                route, row_idx, pts, cum = build_route(rows)
                i_from, i_to = route.index(origin), route.index(dest)
                total = cum[i_to] - cum[i_from]
                try:
                    composition = get(f"/compositions/{date}/{number}")
                except Exception:
                    composition = None
                last_tt = loop_start

            locs = get(f"/train-locations/latest/{number}")
            loc = next((l for l in locs if l.get("departureDate") == date), None)
            now = datetime.now(timezone.utc)

            last_i = max((i for i, r in enumerate(rows) if r.get("actualTime")), default=None)
            start_idx = row_idx[last_i] - 1 if last_i is not None else i_from

            next_stop = next(
                (r for i, r in enumerate(rows)
                 if (last_i is None or i > last_i) and r["type"] == "ARRIVAL"
                 and r.get("commercialStop") and not r.get("actualTime")),
                None,
            )
            dest_arrival = next(
                (r for r in rows if r["stationShortCode"] == dest and r["type"] == "ARRIVAL"), None
            )

            if loc:
                lon, lat = loc["location"]["coordinates"]
                speed = loc.get("speed")
                _, km_route = project((lat, lon), pts, cum, start_idx)
                gps_age = (now - parse_ts(loc["timestamp"])).total_seconds()
            else:
                lat = lon = speed = gps_age = None
                km_route = cum[row_idx[last_i]] if last_i is not None else cum[i_from]

            done = max(0.0, min(total, km_route - cum[i_from]))
            left = total - done
            eta = best_time(dest_arrival) if dest_arrival else None
            delay = rows[last_i].get("differenceInMinutes") if last_i is not None else None
            stop_fracs = [
                (cum[row_idx[i]] - cum[i_from]) / total
                for i, r in enumerate(rows)
                if r["type"] == "ARRIVAL" and r.get("commercialStop") and i_from < row_idx[i] < i_to
            ]
            dest_name = STATIONS[dest][2]

            out.append(f"{train['trainType']} {number}   {STATIONS[origin][2]} -> {dest_name}"
                       f"   updated {now.astimezone(TZ):%H:%M:%S}")
            out.append("")
            route_pos = row_idx[last_i] if last_i is not None else i_from
            section = current_section(composition, route, route_pos)
            max_speed = section.get("maximumSpeed") if section else None
            if speed is None:
                speed_txt = "?"
            elif speed > FAST_KMH:
                speed_txt = f"{GREEN}{speed}{RESET}"
            else:
                speed_txt = str(speed)
            max_txt = f" / {max_speed}" if max_speed else ""
            out.append(f"Speed:           {speed_txt}{max_txt} km/h")
            if lat is not None:
                out.append(f"Coordinates:     {lat:.5f}, {lon:.5f}  (GPS {int(gps_age)} s old)")
            else:
                out.append("Coordinates:     no GPS data")
            out.append(f"Travelled:       {done:6.1f} km from {STATIONS[origin][2]}")
            out.append(f"Remaining:       {left:6.1f} km   (total ~{total:.0f} km)")
            if eta:
                out.append(f"Arrives {dest_name}: {clock(eta)}   in {duration((eta - now).total_seconds())}")
            if delay is not None:
                out.append(f"Delay:           {delay:+d} min (last report "
                           f"{STATIONS[rows[last_i]['stationShortCode']][2]})")
                if delay > 0:
                    for n, cause in enumerate(delay_causes(rows, last_i)[:3]):
                        out.append(f"{'Delay cause:' if n == 0 else '':<17}{cause}")
            out.append("")
            units = composition_units(section)
            out.append(progress_bar(done / total if total else 0, stop_fracs, origin, dest, units))
            out.append(f"{'':{len(origin) + 1}}{done / total * 100 if total else 0:.1f} %")
            if next_stop:
                nt = best_time(next_stop)
                out.append("")
                out.append(f"Next stop:       {STATIONS[next_stop['stationShortCode']][2]} {clock(nt)}"
                           f"  (in {duration((nt - now).total_seconds())})")
        except Exception as e:  # network hiccups etc.: keep going
            out = [f"Error: {e}  (retrying in {INTERVAL} s)"]

        print("\033[2J\033[H" + "\n".join(out), flush=True)
        time.sleep(max(0.5, INTERVAL - (time.time() - loop_start)))


def startup():
    print("Loading stations from Digitraffic...", flush=True)
    load_stations()
    CAUSE_NAMES.update(load_cause_names())


if __name__ == "__main__":
    try:
        startup()
        main()
    except KeyboardInterrupt:
        print()
    except Exception as e:
        print(f"\nError: {e}\n")
        print("Check your internet connection. If the error mentions certificates, run\n"
              "  /Applications/Python*/Install\\ Certificates.command\n"
              "or start the tracker with macOS's own Python: /usr/bin/python3 train_tracker.py")
        if "--debug" in sys.argv or os.environ.get("DEBUG"):
            raise
        sys.exit(1)
