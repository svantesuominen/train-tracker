# train-tracker

Live terminal tracker for Finnish passenger trains. Every 5 seconds it shows:

- speed and GPS coordinates
- distance travelled from your origin station and distance remaining
- arrival time at your destination and time remaining
- current delay and the next stop
- an ASCII progress bar of the journey

```
IC 63   Pasila -> Kajaani   updated 10:36:06

Speed:           100 / 160 km/h
Coordinates:     61.46492, 26.90343  (GPS 4 s old)
Travelled:        225.3 km from Pasila
Remaining:        321.8 km   (total ~547 km)
Arrives Kajaani: 14:24   in 3 h 48 min
Delay:           +2 min (last report Mäntyharju)
Delay cause:     Kohtaus- tai ohitusjärjestelyt (Kouvola)

               [_VR_]-[_VR_]-[_VR_] -->
PSL =====o=====o=====o====|------|-----|-------|------|--------- KAJ
    41.2 %

Next stop:       Mikkeli 10:54  (in 18 min)
```

The train is drawn from its real composition (Digitraffic `/compositions`): the
locomotive as `[=Sr2]`, the restaurant car as `[CAFE]` and other carriages as `[_VR_]`,
front on the right. The order updates when the train reverses (e.g. at Kouvola).
`o` marks stops already passed, `|` stops ahead. In a terminal the travelled track is
green and the track ahead brown, and speeds above 120 km/h are shown in green. Set
`NO_COLOR=1` to turn colours off.

## Requirements

Python 3.9 or newer, standard library only. On macOS the built-in `python3` works
(it may ask to install the Command Line Tools the first time).

## Usage

```bash
python3 train_tracker.py
```

It asks for:

1. **Train number**: just the number, e.g. `63`. Letters such as `IC` are ignored.
2. **From** and **To**: it lists the train's stops with their codes and times. Type a
   station code (`PSL`, `KAJ`) or the start of the name (`pasila`, `kaj`). Case doesn't
   matter. Press Enter to use the first and last stop.

You can skip the questions with arguments:

```bash
python3 train_tracker.py 63 PSL KAJ
```

The tracker always follows the train that is running now: today's departure, or
yesterday's if it is still on the move (overnight trains). Quit with `Ctrl+C`.

## How it works

Data comes from the open [Fintraffic Digitraffic](https://www.digitraffic.fi/rautatieliikenne/)
rail API, no API key needed:

| Endpoint | Used for | Refresh |
|---|---|---|
| `GET /api/v1/metadata/stations` | station codes, names, coordinates | once |
| `GET /api/v1/trains/{date}/{number}` | timetable, actual times, live estimates, delay | 30 s |
| `GET /api/v1/train-locations/latest/{number}` | GPS position and speed | 5 s |
| `GET /api/v1/compositions/{date}/{number}` | locomotive, carriages, restaurant car, max speed | 30 s |
| `GET /api/v1/metadata/*cause-category-codes` | delay cause names (Finnish) | once |

Distances are computed from a polyline through every station on the train's timetable
(including the ones it passes without stopping), and the GPS position is projected onto
that line. This runs a few percent short of the official track kilometres.

## Data

Train data © Fintraffic, licensed under CC BY 4.0.
