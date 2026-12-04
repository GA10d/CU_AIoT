"""Answers for the time / place / weather sentences, formatted for a 128x64 OLED (16 x 8 chars).

Location comes from the ESP32's public IP (the address its polls arrive from), looked up on
ip-api.com, the same service lab 5 used; weather from Open-Meteo (no API key needed).
Set HOME_LAT / HOME_LON (and optionally HOME_CITY, HOME_TZ) to pin the location instead,
e.g. when the IP lookup puts the campus network somewhere odd.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

TIMEOUT = 6
LOCATION_TTL = 3600
WEATHER_TTL = 600
COLS = 16

# WMO weather codes (Open-Meteo) -> short text
WMO = {0: "Clear", 1: "Mostly clear", 2: "Partly cloudy", 3: "Overcast", 45: "Fog", 48: "Fog",
       51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle", 56: "Icy drizzle", 57: "Icy drizzle",
       61: "Light rain", 63: "Rain", 65: "Heavy rain", 66: "Freezing rain", 67: "Freezing rain",
       71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains",
       80: "Rain showers", 81: "Rain showers", 82: "Heavy showers", 85: "Snow showers",
       86: "Snow showers", 95: "Thunderstorm", 96: "Thunder + hail", 99: "Thunder + hail"}
RAIN_CODES = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}
SNOW_CODES = {71, 73, 75, 77, 85, 86}

_cache: dict = {}
_lock = threading.Lock()


def _get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "asl-home/1.0"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read().decode())


def _cached(key, ttl: float, fetch):
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    value = fetch()
    with _lock:
        _cache[key] = (time.time(), value)
    return value


def wrap(text: str, cols: int = COLS) -> list[str]:
    """Word-wrap to the OLED's 16 columns (long words are cut)."""
    lines, cur = [], ""
    for word in str(text).split():
        while len(word) > cols:
            if cur:
                lines.append(cur)
                cur = ""
            lines.append(word[:cols])
            word = word[cols:]
        if not cur:
            cur = word
        elif len(cur) + 1 + len(word) <= cols:
            cur += " " + word
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def ascii_only(text: str) -> str:
    return "".join(c if 32 <= ord(c) < 127 else "?" for c in str(text))


# ---------------------------------------------------------------------------------------

def locate(ip: str | None) -> dict:
    """{"city", "region", "country", "lat", "lon", "timezone"} for the device's public IP."""
    if os.environ.get("HOME_LAT") and os.environ.get("HOME_LON"):
        return {"city": os.environ.get("HOME_CITY", "Home"), "region": "", "country": "",
                "lat": float(os.environ["HOME_LAT"]), "lon": float(os.environ["HOME_LON"]),
                "timezone": os.environ.get("HOME_TZ", "America/New_York"), "source": "config"}
    public = None
    try:
        if ip and ipaddress.ip_address(ip).is_global:
            public = ip
    except ValueError:
        pass

    def fetch():
        # without an address ip-api looks up the caller, i.e. this server (local tests)
        url = "http://ip-api.com/json/" + (urllib.parse.quote(public) if public else "")
        data = _get_json(url + "?fields=status,message,city,regionName,country,countryCode,lat,lon,timezone")
        if data.get("status") != "success":
            raise OSError(f"location lookup failed: {data.get('message', 'unknown')}")
        return {"city": data.get("city") or "Unknown", "region": data.get("regionName", ""),
                "country": data.get("country", ""), "country_code": data.get("countryCode", ""),
                "lat": data["lat"], "lon": data["lon"],
                "timezone": data.get("timezone") or "UTC",
                "source": "device ip" if public else "server ip"}
    return _cached(("loc", public), LOCATION_TTL, fetch)


def weather(lat: float, lon: float) -> dict:
    def fetch():
        q = urllib.parse.urlencode({
            "latitude": round(lat, 3), "longitude": round(lon, 3), "timezone": "auto",
            "current": "temperature_2m,relative_humidity_2m,is_day,precipitation,rain,showers,"
                       "snowfall,weather_code,cloud_cover",
            "hourly": "precipitation", "past_hours": 6, "forecast_hours": 1,
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                     "precipitation_probability_max,precipitation_sum,snowfall_sum",
            "forecast_days": 2})
        return _get_json("https://api.open-meteo.com/v1/forecast?" + q)
    return _cached(("wx", round(lat, 2), round(lon, 2)), WEATHER_TTL, fetch)


# ---------------------------------------------------------------------------------------

def time_screen(loc: dict) -> dict:
    tz = ZoneInfo(loc["timezone"])
    now = dt.datetime.now(tz)
    lines = [now.strftime("%a %b %d %Y"), ascii_only(loc["city"])[:COLS]]
    zone = ascii_only(loc["timezone"].split("/")[-1].replace("_", " "))[:COLS]
    if zone != lines[-1]:
        lines.append(zone)
    return {"title": "TIME", "clock": {"h": now.hour, "m": now.minute, "s": now.second},
            "lines": lines}


def place_screen(loc: dict) -> dict:
    lines = wrap(ascii_only(loc["city"]))
    if loc.get("region") and loc["region"] != loc["city"]:
        lines += wrap(ascii_only(loc["region"]))
    if loc.get("country"):
        lines += wrap(ascii_only(loc["country"]))
    lines.append(f"{loc['lat']:.3f},{loc['lon']:.3f}")
    return {"title": "PLACE", "lines": lines[:5]}


def weather_screen(what: str, loc: dict) -> dict:
    w = weather(loc["lat"], loc["lon"])
    cur, daily = w["current"], w["daily"]
    code = int(cur.get("weather_code", 0))
    temp = cur.get("temperature_2m")
    now_line = f"{temp:.0f}C {WMO.get(code, '')}"[:COLS]
    i = 1 if len(daily.get("time", [])) > 1 else 0          # tomorrow
    t_code = int(daily["weather_code"][i])
    tmr_line = f"{daily['temperature_2m_min'][i]:.0f}-{daily['temperature_2m_max'][i]:.0f}C {WMO.get(t_code, '')}"[:COLS]
    big = None
    if what == "rain_now":
        raining = (cur.get("rain") or 0) + (cur.get("showers") or 0) > 0 or code in RAIN_CODES
        answer, lines = ("YES" if raining else "NO"), ["Raining now" if raining else "No rain now", now_line]
    elif what == "rain_tomorrow":
        p = daily.get("precipitation_probability_max", [None] * 2)[i]
        mm = daily.get("precipitation_sum", [0] * 2)[i] or 0
        likely = (p is not None and p >= 50) or t_code in RAIN_CODES
        answer = "LIKELY" if likely else "UNLIKELY"
        lines = [f"Rain chance {p}%" if p is not None else f"Rain {mm:.1f} mm", tmr_line]
    elif what == "snow_tomorrow":
        cm = daily.get("snowfall_sum", [0] * 2)[i] or 0
        likely = cm > 0 or t_code in SNOW_CODES
        answer = "YES" if likely else "NO"
        lines = [f"Snow {cm:.1f} cm" if likely else "No snow expected", tmr_line]
    elif what == "hot":
        answer = "HOT" if temp >= 28 else "WARM" if temp >= 20 else "MILD" if temp >= 12 else "COLD"
        big = f"{temp:.0f}C"
        lines = [f"It is {answer.lower()}", WMO.get(code, "")]
    elif what == "sun":
        day = bool(cur.get("is_day", 1))
        sunny = day and code in (0, 1)
        answer = "YES" if sunny else "NO"
        lines = ["Sunny" if sunny else ("It's night" if not day else WMO.get(code, "Not sunny")), now_line]
    elif what == "cloud":
        cover = cur.get("cloud_cover", 0)
        cloudy = cover >= 60 or code in (3, 45, 48)
        answer = "YES" if cloudy else "NO"
        lines = [f"Cloud cover {cover}%", now_line]
    elif what == "wet":
        past = [v or 0 for v in w.get("hourly", {}).get("precipitation", [])]
        mm = sum(past)
        wet = mm >= 0.2 or code in RAIN_CODES | SNOW_CODES
        answer = "WET" if wet else "DRY"
        lines = [f"{mm:.1f} mm last 6 h", now_line]
    else:
        answer, lines = WMO.get(code, ""), [now_line]
    return {"title": "WEATHER", "big": big or answer, "lines": lines + [ascii_only(loc["city"])[:COLS]]}


def answer_screen(intent: str, ip: str | None) -> dict:
    """The OLED screen answering a time / place / weather sentence."""
    loc = locate(ip)
    if intent == "time":
        return time_screen(loc)
    if intent == "place":
        return place_screen(loc)
    if intent.startswith("weather:"):
        return weather_screen(intent.split(":", 1)[1], loc)
    raise ValueError(f"unknown intent {intent}")
