#!/usr/bin/env python3
"""HNI MeshCore gateway v2.2 — independent NWS relay, no email or Pushover."""
import argparse
import asyncio
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo
import config_local as config

BASE = Path(__file__).resolve().parent
HISTORY = BASE / "alert_history.json"
LOCK = BASE / ".gateway.lock"
MONTHLY = BASE / "last_monthly_test.txt"
SCHEDULE_STATE = BASE / "weather_schedule.json"
PORT = config.MESHCORE_PORT
CLI = Path(config.MESHCORE_CLI)
CHANNEL = config.CHANNEL
CHANNEL_NAME = config.CHANNEL_NAME
MAX_BYTES = 140
DELAY = 10
POLL = 120
RETENTION = 30 * 86400
TZ = ZoneInfo(config.TIMEZONE)
WEATHER_TIMES = ("08:00", "12:00", "18:00", "22:00")
# County UGC and public forecast zone UGC. Display matching zones, not entire
# multi-state areaDesc; use a concise NWS excerpt in each alert.
AREAS = config.AREAS

def now():
    return datetime.now(TZ)

def clean(value):
    return " ".join(str(value or "").split())

def log(message):
    print(message, flush=True)

def atomic_json(path, data):
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    temp.replace(path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def read_json(path, default):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return default

def load_history():
    data = read_json(HISTORY, {})
    if not isinstance(data, dict):
        raise ValueError("Invalid history; refusing to send until repaired")
    # Existing v1 alert ID -> timestamp records remain valid.
    for key, val in list(data.items()):
        if isinstance(val, (int, float)):
            data[key] = {"updated": val, "completed": True, "next": 0}
        elif not isinstance(val, dict) or "updated" not in val:
            raise ValueError("Invalid history entry: " + key)
    return {k: v for k, v in data.items()
            if time.time() - v["updated"] < RETENTION}

def packets(message, numbered=False):
    # Preserve every non-whitespace character; split at spaces when possible.
    # Explicit UTF-8 byte ceiling includes part labels; IDs stay internal.
    message = clean(message)
    if not message:
        return []
    single = f"[1/1] {message}" if numbered else message
    if len(single.encode("utf-8")) <= MAX_BYTES:
        return [single]
    limit = MAX_BYTES - 16
    if limit < 4:
        raise ValueError("Invalid packet budget")
    parts, current = [], ""
    for word in clean(message).split():
        if len(word.encode("utf-8")) > limit:
            if current:
                parts.append(current)
                current = ""
            for char in word:
                if len((current + char).encode("utf-8")) > limit:
                    parts.append(current)
                    current = ""
                current += char
            continue
        candidate = (current + " " + word).strip()
        if len(candidate.encode("utf-8")) > limit:
            parts.append(current)
            current = word
        else:
            current = candidate
    if current:
        parts.append(current)
    result = [f"[{i}/{len(parts)}] {part}"
              for i, part in enumerate(parts, 1)]
    if any(len(p.encode("utf-8")) > MAX_BYTES for p in result):
        raise ValueError("Packet exceeds byte limit")
    return result

def timestamp(value):
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()

def deadline(a):
    return timestamp(a.get("expires"))

def local_areas(a):
    geocode = a.get("geocode") or {}
    codes = set(geocode.get("UGC") or [])
    codes.update(str(u).rstrip("/").rsplit("/", 1)[-1]
                 for u in a.get("affectedZones") or [])
    # SAME codes are 6 digits: subdivision + state/county FIPS.
    for same in geocode.get("SAME") or []:
        same = str(same)
        if len(same) == 6 and same.isdigit():
            st = config.SAME_STATE_CODES.get(same[1:3])
            if st:
                county = st + "C" + same[3:]
                # Prefer precise zone codes when provided for that county.
                # SAME codes are used only if no UGC/affected zone was supplied.
                if not geocode.get("UGC") and not a.get("affectedZones"):
                    codes.add(county)
    return sorted({AREAS[c] for c in codes if c in AREAS})

def eligible(a):
    return (a.get("status") == "Actual"
            and a.get("messageType") in ("Alert", "Update")
            and (clean(a.get("response")).lower() in ("execute", "monitor", "shelter", "evacuate", "prepare", "avoid")
                 or "warning" in clean(a.get("event")).lower()
                 or "watch" in clean(a.get("event")).lower())
            and bool(local_areas(a))
            and (deadline(a) is None or deadline(a) > time.time()))

def summary(a, areas):
    """Short relay, not a substitute for the complete official NWS bulletin."""
    locations = ", ".join(sorted(set(areas)))
    event = clean(a.get("event")) or "Weather Alert"
    fields = [f"NWS {event}", locations]
    when = a.get("ends") or a.get("expires")
    if when:
        end = datetime.fromisoformat(when.replace("Z", "+00:00")).astimezone(TZ)
        label = "Ends" if a.get("ends") else "Bulletin expires"
        fields.append(f"{label} {end:%b %d %I:%M %p %Z}")
    source = "Summary; full alert: weather.gov"
    # Match the actual packet splitter, including its part numbers.
    def fits(items, count):
        return len(packets(" | ".join(items + [source]), numbered=True)) <= count

    important = ("warning" in event.lower() or
                 a.get("severity") in ("Extreme", "Severe"))
    budget = 3 if important else 2

    # Prefer the official WHAT section, not the duplicated headline,
    # full affected-area list, long description, or END ALERT footer.
    desc = str(a.get("description") or "")
    match = re.search(r"(?:^|\n)\s*\*?\s*WHAT\s*\.\.\.\s*(.*?)(?=\n\s*\*?\s*(?:WHERE|WHEN|IMPACTS|ADDITIONAL DETAILS)\s*\.\.\.|\Z)",
                      desc, re.IGNORECASE | re.DOTALL)
    hazard = clean(match.group(1) if match else desc)
    # First complete sentence only. Do not truncate a sentence mid-instruction.
    def first_sentence(text):
        return re.split(r"(?<=[.!?])\s+", clean(text), maxsplit=1)[0]

    hazard = first_sentence(hazard)
    advice = first_sentence(a.get("instruction"))
    # Prefer useful hazard specifics to reprinting the headline. For serious
    # warnings give the official action priority if it fits.
    candidates = ([("Action", advice), ("What", hazard)] if important
                  else [("What", hazard), ("Action", advice)])
    for label, value in candidates:
        if value:
            item = f"{label}: {value}"
            if fits(fields + [item], budget):
                fields.append(item)
    return " | ".join(fields + [source])


def fingerprint(a, areas):
    # Include material content, location, issue/expiry times; never merge
    # different warning instructions just because their event names match.
    values = [areas] + [clean(a.get(k)) for k in
        ("event", "headline", "description", "instruction", "severity",
         "effective", "onset", "ends", "expires")]
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()

def fetch_alerts():
    import requests
    found = {}
    for state in config.NWS_STATES:
        url = "https://api.weather.gov/alerts/active"
        params = {"area": state}
        try:
            seen = set()
            while url:
                if url in seen or not url.startswith("https://api.weather.gov/"):
                    raise ValueError("Invalid NWS pagination")
                seen.add(url)
                r = requests.get(url, params=params, headers={
                    "User-Agent": config.NWS_USER_AGENT,
                    "Accept": "application/geo+json"}, timeout=20)
                r.raise_for_status()
                body = r.json()
                for feature in body.get("features", []):
                    a = feature.get("properties") or {}
                    ident = a.get("id") or feature.get("id")
                    if ident and eligible(a):
                        found[ident] = a
                url = (body.get("pagination") or {}).get("next")
                params = None
        except (requests.RequestException, ValueError, TypeError) as exc:
            log(f"NWS {state} fetch failed: {type(exc).__name__}")
    return found

def priority(a):
    severity = {"Extreme": 0, "Severe": 1, "Moderate": 2, "Minor": 3}
    return (severity.get(a.get("severity"), 4),
            0 if "Warning" in a.get("event", "") else 1,
            0 if a.get("urgency") == "Immediate" else 1)

async def radio(message=None):
    from meshcore import MeshCore
    mc = await MeshCore.create_serial(PORT)
    if mc is None:
        raise RuntimeError("MeshCore connection failed")
    try:
        ch = await mc.commands.get_channel(CHANNEL)
        if not ch or ch.type.name != "CHANNEL_INFO" or ch.payload.get("channel_name") != CHANNEL_NAME:
            raise RuntimeError("Configured channel verification failed; no transmission")
        if message is not None:
            result = await mc.commands.send_chan_msg(CHANNEL, message)
            if result is None or result.type.name not in ("MSG_OK", "OK", "MSG_SENT"):
                raise RuntimeError("Radio did not confirm acceptance")
            log("Radio accepted packet (not an RF delivery acknowledgment)")
        else:
            log("Radio connected; configured channel verified")
    finally:
        await mc.disconnect()

def radio_call(message=None):
    interpreter = CLI.resolve().parent / "python"
    command = [str(interpreter), str(Path(__file__).resolve()), "--radio-check" if message is None else "--radio-send"]
    if message is not None:
        command.append(message)
    try:
        subprocess.run(command, check=True, timeout=45)
        return True
    except (OSError, subprocess.SubprocessError) as exc:
        log(f"MeshCore radio command failed: {type(exc).__name__}")
        return False

def send_part(part):
    # Retry on failure. A timeout may mean acceptance was not observed;
    # at-least-once retry can duplicate one packet rather than lose it.
    for attempt in range(3):
        log(f"MeshCore TX ({len(part.encode('utf-8'))} bytes): {part}")
        if radio_call(part):
            return True
        if attempt < 2:
            time.sleep(15 * (2 ** attempt))
    return False

def send_text(text):
    for part in packets(text):
        if not send_part(part):
            return False
        time.sleep(DELAY)
    return True

def check_alerts(preview=False):
    history = load_history()
    alerts = fetch_alerts()
    by_hash = {}
    for ident, a in sorted(alerts.items(), key=lambda item: priority(item[1])):
        areas = local_areas(a)
        digest = fingerprint(a, areas)
        by_hash.setdefault(digest, []).append((ident, a, areas))
    if not preview:
        atomic_json(HISTORY, history)
    for digest, group in by_hash.items():
        ident, a, areas = group[0]
        ids = [item[0] for item in group]
        if all(history.get(i, {}).get("completed") for i in ids):
            log(f"Skipping previously submitted {a.get('event')}: {ident}")
            continue
        key = "content:" + digest
        record = history.get(key)
        if record is None and any(history.get(i, {}).get("completed") for i in ids):
            # v1 history or another ID in the equivalent group was sent.
            record = {"completed": True, "updated": time.time(), "next": 0}
        if record and record.get("completed"):
            if not preview:
                for i in ids:
                    history[i] = {"completed": True, "updated": record["updated"], "next": 0}
                history[key] = record
                atomic_json(HISTORY, history)
            log(f"Skipping equivalent alert: {ident}")
            continue
        parts = packets(summary(a, areas), numbered=True)
        if preview:
            log(f"{a.get('event')} — {len(parts)} packets; {', '.join(areas)}")
            for part in parts:
                log(part)
            continue
        if not record:
            record = {"completed": False, "updated": time.time(), "next": 0,
                      "parts": parts, "expires": deadline(a)}
            history[key] = record
            atomic_json(HISTORY, history)
        # Use original stored packet boundaries after a restart.
        for idx in range(record["next"], len(record["parts"])):
            if deadline(a) is not None and deadline(a) <= time.time():
                log(f"Alert expired; stopping: {ident}")
                break
            if not send_part(record["parts"][idx]):
                log(f"Partial alert saved; retry later: {ident}")
                return False
            record["next"] = idx + 1
            record["updated"] = time.time()
            atomic_json(HISTORY, history)
            time.sleep(DELAY)
        if record["next"] == len(record["parts"]):
            record["completed"] = True
            record.pop("parts", None)
            for i in ids:
                history[i] = {"completed": True, "updated": time.time(), "next": 0}
            atomic_json(HISTORY, history)
            log(f"Alert submitted: {ident}")
    return True

def weather():
    import requests
    try:
        r = requests.get("https://api.weatherapi.com/v1/current.json",
                         params={"key": config.WEATHER_API_KEY, "q": config.LOCATION},
                         timeout=15)
        r.raise_for_status()
        c = r.json()["current"]
        text = (f"HNI WX {config.LOCATION} {now():%m/%d %I:%M %p %Z}: "
                f"{c['condition']['text']}; {c['temp_f']}°F, feels {c['feelslike_f']}°F; "
                f"humidity {c['humidity']}%; wind {c['wind_dir']} {c['wind_mph']} mph, "
                f"gust {c.get('gust_mph', 0)} mph; visibility {c['vis_miles']} mi.")
        return send_text(text)
    except (requests.RequestException, KeyError, ValueError, TypeError):
        # Avoid logging request URL containing the key.
        log("WeatherAPI request/data failed")
        return False

def monthly():
    date = now()
    if date.day != 1 or date.strftime("%H:%M") < "12:00":
        return True
    month = date.strftime("%Y-%m")
    if MONTHLY.exists() and MONTHLY.read_text().strip() == month:
        return True
    if send_text(f"HNI MeshCore EAS Gateway — MONTHLY GATEWAY TEST ONLY. {date:%Y-%m-%d %H:%M %Z}"):
        temp = MONTHLY.with_suffix(".tmp")
        temp.write_text(month)
        temp.replace(MONTHLY)
        return True
    return False

def guarded(func):
    try:
        return func()
    except Exception as exc:
        log(f"{func.__name__} failed: {type(exc).__name__}: {exc}")
        return False

def serve():
    log("HNI MeshCore EAS Gateway v2.2")
    # Active warnings before routine transmissions. Do not resend startup
    # weather on every process restart; scheduled weather has its own state.
    announced = False
    while True:
        cycle_started = time.monotonic()
        if guarded(check_alerts):
            date = now()
            if not announced:
                announced = guarded(lambda: send_text(f"HNI MeshCore EAS Gateway activated {now():%Y-%m-%d %H:%M %Z}"))
            # Catch a weather slot even if the preceding alert took several minutes.
            # Only send the latest due daily observation; never replay stale slots.
            due = [slot for slot in WEATHER_TIMES if slot <= date.strftime("%H:%M")]
            if due:
                state = read_json(SCHEDULE_STATE, {})
                key = date.strftime("%Y-%m-%d") + " " + due[-1]
                if state.get("slot") != key and guarded(weather):
                    atomic_json(SCHEDULE_STATE, {"slot": key})
            guarded(monthly)
        time.sleep(max(1, POLL - (time.monotonic() - cycle_started)))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--preview", action="store_true")
    action.add_argument("--alerts", action="store_true")
    action.add_argument("--weather", action="store_true")
    action.add_argument("--monthly", action="store_true")
    action.add_argument("--check-radio", action="store_true")
    action.add_argument("--radio-check", action="store_true", help=argparse.SUPPRESS)
    action.add_argument("--radio-send", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not CHANNEL_NAME or not config.NWS_STATES or not AREAS or not config.NWS_USER_AGENT:
        sys.exit("Configure channel, NWS states, areas and User-Agent in config_local.py first.")
    # Private subprocess entry points: parent owns gateway lock.
    if args.radio_check or args.radio_send is not None:
        asyncio.run(radio(args.radio_send))
        return
    if args.preview:
        check_alerts(preview=True)
        return
    with LOCK.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("MeshCore gateway already owns the lock. Stop its service before a manual radio operation.")
        if args.check_radio:
            sys.exit(0 if radio_call() else 1)
        if args.alerts:
            sys.exit(0 if check_alerts() else 1)
        if args.weather:
            sys.exit(0 if weather() else 1)
        if args.monthly:
            sys.exit(0 if monthly() else 1)
        serve()

if __name__ == "__main__":
    main()
