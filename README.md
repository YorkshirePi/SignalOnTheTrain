# SignalOnTheTrain

Predict the mobile-phone coverage on your regular train journey. You run the app
on your PC with the PC tethered by wire to your phone's hotspot; as the train
travels it measures the mobile link, and you tap each station as the train calls
at it. After a test run in each direction, the app builds a coverage **map** and
shows a live **timeline** of when the next red / amber / green stretch will be
and how long it will last.

The route is fixed: **Beverley · Cottingham · Hull · Brough · Howden · Selby ·
Doncaster · Retford · Grantham · London King's Cross** (and the reverse on the
way home).

**Approximation, not a radio reading.** The PC can't read your phone's signal
bars directly. Instead every couple of seconds it opens a tiny TCP connection
through the tethered link and measures how long it takes and whether it
succeeds. When your phone's reception drops, those connections slow down and
fail, so latency + packet loss is a faithful *proxy* for reception. Each probe
sends no payload, so it costs almost no mobile data.

## How it works

1. **Tether the PC to your phone by wire** and enable USB tethering / personal
   hotspot, so the PC's internet goes through the phone's mobile connection.
2. **Choose your direction of travel** (Towards London / Towards Beverley).
3. **That's it — no tapping needed.** The app knows the published timetable, so
   it works out which train you're on and where it is from the clock alone, and
   shows the coverage ahead: coloured red/amber/green bands, station arrival
   times, a moving "now" marker, and a countdown to the next change ("GREEN now,
   changes to RED in 2 min, lasting 4 min"). While you travel it measures the
   mobile link and, once the schedule says the train has reached the next
   station, records that leg into the coverage map — automatically.

### If a button press is missed, it doesn't matter

Because position comes from the timetable, you never *have* to press anything.
The station buttons are only there for **calibration**: if the train is running
late or early, tap the station as you arrive and the app measures the delay and
shifts the whole timeline to match. Miss a tap and it just assumes the schedule
until you correct it. The two first/last services each way are seeded in
`backend/app/timetable.py`; add more services or edit times there.

**It never stops learning.** Every journey the app is running adds fresh runs to
the map — both automatically from the timetable and from any station taps you
make. Newer runs count for more than older ones (a configurable "recency"
weighting), so the map tracks how coverage actually changes over time (new
masts, network changes) rather than being frozen at the first measurement. The
coverage-map section shows how many runs it has learned from. Only the most
recent runs per leg are kept, so the saved map keeps improving without the file
growing forever.

Green / amber / red thresholds, the probe targets, and the sampling interval are
all adjustable via the `/api/settings` endpoint.

## Running as a standalone .exe (Windows)

Same build system as [BEVoarMap](https://github.com/YorkshirePi/BEVoarMap):
`SignalOnTheTrain` can be built into a single `SignalOnTheTrain.exe` that
bundles the app and all its Python dependencies, so it runs on any Windows
machine with Python installed.

1. **Build it once** (and again after pulling code changes): install
   [Python 3.11+](https://www.python.org/downloads/) (check "Add python.exe to
   PATH" during setup), then double-click `build_exe.bat` in the repo root. It
   creates an isolated build environment, installs dependencies, and runs
   PyInstaller. This step needs internet access and takes a minute or two.
2. **Run it**: double-click the resulting `backend\dist\SignalOnTheTrain.exe`.
   It starts a local server and opens the app in your browser automatically.
   Leave the console window open while using the app; closing it stops the
   server. The exe is self-contained at this point — copy it anywhere.

The learned coverage map is stored under
`%LOCALAPPDATA%\SignalOnTheTrain\data` so it persists across runs of the exe.

## Running from source (development)

```bash
cd backend
pip install -r requirements.txt
python launcher.py          # opens the browser automatically
# ...or, for auto-reload during development:
uvicorn app.main:app --reload --port 8765
```

Then open http://localhost:8765. The frontend is static HTML/CSS/JS served
directly by the FastAPI app (`frontend/`). In this mode the coverage map is
stored under `backend/data/` (git-ignored) instead of `%LOCALAPPDATA%`.

## Running the tests

```bash
cd backend
pip install -r requirements.txt
pytest
```

## How the numbers work

- **Quality score (0–100)** per window of probes: latency is mapped to a score
  (≤80 ms → 100, ≥600 ms → 0, linear between) and multiplied by the success
  rate, so occasional loss drags a fast link down and heavy loss (≥60% of a
  window) forces a red regardless of latency. Defaults are tunable.
- **RAG bands**: score ≥70 is green, ≥35 is amber, otherwise red; no samples is
  "unknown" (shown hatched — take a test run to fill that leg in).
- **A leg's profile** is the score sampled at 24 evenly spaced points along the
  leg, normalised to 0..1 progress so runs of slightly different duration line
  up. The map is a recency-weighted average of every recorded run of that leg;
  the timeline projects those profiles forward using each leg's typical recorded
  duration. Recency weighting and the number of runs kept per leg are tunable
  via `/api/settings` (`learning.recency`, `learning.max_runs_per_leg`).

## Data handling

Everything stays on your PC. The only network traffic the app itself makes is
the tiny TCP handshake probes to public anycast resolvers (1.1.1.1, 8.8.8.8,
9.9.9.9 by default) to measure the link — no data about your journey leaves the
machine, and nothing is uploaded anywhere.
