
def deg_to_compass(deg):
    if deg is None:
        return "secteur ouest"
    try:
        val = int((float(deg) / 45) + 0.5) % 8
        sectors = ["Nord", "Nord-Est", "Est", "Sud-Est", "Sud", "Sud-Ouest", "Ouest", "Nord-Ouest"]
        return f"secteur {sectors[val]}"
    except Exception:
        return "secteur ouest"
import os
import sys
import json
import datetime
import urllib.request
import urllib.error
import re
from dotenv import load_dotenv

# Load env from project root
load_dotenv(dotenv_path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env"))
load_dotenv(dotenv_path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env.local"))

import unicodedata

FRENCH_WEEKDAYS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
FRENCH_MONTHS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
                 "septembre", "octobre", "novembre", "décembre"]

def normalize_city(name):
    s = str(name).strip().lower()
    return ''.join(c for c in unicodedata.normalize('NFD', s) if unicodedata.category(c) != 'Mn')

OPENROUTER_MODEL = os.environ.get("OPENROUTER_MODEL", "openai/gpt-6.1-terra")
OPENROUTER_VISION_MODEL = os.environ.get("OPENROUTER_VISION_MODEL", "google/gemini-3.8-flash")
OPENROUTER_VISION_FALLBACKS = [
    "google/gemini-3-flash-preview",
    "google/gemini-2.5-flash-lite",
    "openai/gpt-6.1-terra",
]
OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"

_MF_TOKEN = None
_MF_CITY_CACHE = {}  # coord_key -> {date_str: dict}
_MF_CSV_CACHE = {}   # (csv_dir, region_key) -> mf_data dict

MF_CAT_LABELS = {
    0: 'SOLEIL', 1: 'PEU NUAGEUX', 2: 'NUAGEUX', 3: 'TRÈS NUAGEUX',
    4: 'COUVERT', 5: 'SOLEIL VOILÉ', 6: 'AVERSES', 7: 'PLUIE FAIBLE',
    8: 'PLUIE FORTE', 9: 'NEIGE', 10: 'ORAGEUX', 11: 'ORAGES & GRÊLE', 12: 'BROUILLARD'
}

def _rot13(s):
    return s.translate(str.maketrans(
        'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz',
        'NOPQRSTUVWXYZABCDEFGHIJKLMnopqrstuvwxyzabcdefghijklm'
    ))


def _get_mf_token(force_refresh=False):
    """Retrieve and cache Météo-France Token 0 (mfsession cookie rot13)."""
    global _MF_TOKEN
    if _MF_TOKEN and not force_refresh:
        return _MF_TOKEN
    import urllib.parse
    for url in ("https://vigilance.meteofrance.fr/fr", "https://meteofrance.com"):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"})
            with urllib.request.urlopen(req, timeout=12) as resp:
                for cookie_hdr in resp.headers.get_all("Set-Cookie") or []:
                    m = re.search(r"mfsession=([^;]+)", cookie_hdr)
                    if m:
                        _MF_TOKEN = _rot13(urllib.parse.unquote(m.group(1)))
                        return _MF_TOKEN
        except Exception:
            pass
    return None


def _map_mf_icon(icon):
    """Map Météo-France weather_icon code (p1..p30) to internal 0..12 code."""
    if not icon:
        return 0
    icon = str(icon).lower().strip()
    icon_prefix = icon[:-1] if (icon.endswith("j") or icon.endswith("n")) else icon
    mapping = {
        'p1': 0, 'p1bis': 1, 'p2': 2, 'p3': 2, 'p4': 5, 'p5': 3, 'p6': 4, 'p6bis': 12,
        'p7': 6, 'p8': 7, 'p9': 8, 'p10': 7, 'p11': 6, 'p12': 6, 'p12bis': 6,
        'p13': 6, 'p14': 7, 'p14bis': 6, 'p15': 12, 'p16': 12, 'p16bis': 10, 'p17': 12,
        'p18': 9, 'p19': 9, 'p20': 9, 'p21': 9, 'p22': 9, 'p23': 9,
        'p26': 10, 'p27': 10, 'p28': 10, 'p29': 10, 'p30': 10,
    }
    if icon_prefix in mapping:
        return mapping[icon_prefix]
    return mapping.get(icon_prefix.replace("bis", ""), 0)

try:
    from zoneinfo import ZoneInfo
except ImportError:
    try:
        from backports.zoneinfo import ZoneInfo
    except ImportError:
        ZoneInfo = None


def paris_today():
    """Return current date in Europe/Paris timezone."""
    if ZoneInfo:
        try:
            return datetime.datetime.now(ZoneInfo("Europe/Paris")).date()
        except Exception:
            pass
    return datetime.date.today()


def get_cartes_dir():
    """Return path to cartes_alertes directory (repo-local first, then Desktop fallback)."""
    project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    repo_cartes = os.path.abspath(os.path.join(project_root, "..", "cartes_alertes"))
    if os.path.exists(repo_cartes):
        return repo_cartes
    return os.path.join(os.path.expanduser("~"), "Desktop", "cartes_alertes")


def french_date(date_obj, include_year=True):
    wd = FRENCH_WEEKDAYS[date_obj.weekday()]
    mo = FRENCH_MONTHS[date_obj.month - 1]
    if include_year:
        return f"{wd} {date_obj.day} {mo} {date_obj.year}"
    return f"{wd} {date_obj.day} {mo}"


def get_api_key():
    return os.environ.get("OPENROUTER_API_KEY")


def _compute_window_mf_code(codes):
    """Align period sky picto with index.html Option 3 (3-hour window severity/mode)."""
    valid = [c for c in codes if c is not None]
    if not valid:
        return None
    severe = [c for c in valid if c >= 6]
    if severe:
        priority = [11, 10, 9, 8, 7, 6, 12]
        severe.sort(key=lambda c: priority.index(c) if c in priority else 99)
        return severe[0]
    counts = {}
    for c in valid:
        counts[c] = counts.get(c, 0) + 1
    tie_priority = [4, 3, 2, 1, 5, 0]
    best_code = valid[0]
    best_count = -1
    for c, cnt in counts.items():
        if cnt > best_count:
            best_count = cnt
            best_code = c
        elif cnt == best_count:
            c_idx = tie_priority.index(c) if c in tie_priority else 99
            b_idx = tie_priority.index(best_code) if best_code in tie_priority else 99
            if c_idx < b_idx:
                best_code = c
    return best_code


def _load_hourly_windows(csv_dir, hourly_files):
    """Aggregate morning/afternoon MF sky codes plus wind, gusts, direction and rain from hourly CSVs."""
    import csv
    hourly_buckets = {}  # (key, date_str) -> {"morning": [], "afternoon": [], "winds": [], "gusts": [], "dirs": [], "rains": [], "has_wdir": False}
    for fname in hourly_files:
        fpath = os.path.join(csv_dir, fname)
        if not os.path.exists(fpath):
            continue
        try:
            with open(fpath, "r", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f, delimiter=";")
                has_wdir_col = bool(reader.fieldnames and "winddirection_10m" in reader.fieldnames)
                for row in reader:
                    date_str = (row.get("Date") or "").strip()
                    heure = (row.get("Heure") or "").strip()
                    if not date_str or not heure:
                        continue
                    try:
                        hour = int(heure.split(":")[0])
                        code = int(row.get("weathercode", 0))
                    except (ValueError, TypeError):
                        continue
                    cname = normalize_city(row.get("Ville", ""))
                    try:
                        lat_val = float(row.get("Latitude", 0))
                        lon_val = float(row.get("Longitude", 0))
                        coord_key = f"{round(lat_val, 2)}_{round(lon_val, 2)}"
                    except (ValueError, TypeError):
                        coord_key = None

                    ws = row.get("windspeed_10m")
                    wg = row.get("wind_gusts_10m")
                    pr = row.get("precipitation")
                    wd = row.get("winddirection_10m") if has_wdir_col else None
                    for k in (coord_key, cname):
                        if not k:
                            continue
                        b = hourly_buckets.setdefault((k, date_str), {
                            "morning": [], "afternoon": [], "winds": [], "gusts": [], "dirs": [], "rains": [], "has_wdir": False
                        })
                        if hour in (8, 9, 10):
                            b["morning"].append(code)
                        elif hour in (14, 15, 16):
                            b["afternoon"].append(code)
                        if has_wdir_col:
                            b["has_wdir"] = True
                        try:
                            if ws not in (None, ""):
                                b["winds"].append(float(ws))
                            if wg not in (None, ""):
                                b["gusts"].append(float(wg))
                            if pr not in (None, ""):
                                b["rains"].append(float(pr))
                            if wd not in (None, ""):
                                b["dirs"].append((float(ws or 0), float(wd)))
                        except (ValueError, TypeError):
                            pass
        except Exception:
            pass
    windows = {}
    for key_pair, buckets in hourly_buckets.items():
        m_code = _compute_window_mf_code(buckets["morning"])
        a_code = _compute_window_mf_code(buckets["afternoon"])
        wind_max = int(round(max(buckets["winds"]) / 5.0) * 5) if buckets["winds"] else None
        gust_max = int(round(max(buckets["gusts"]) / 5.0) * 5) if buckets["gusts"] else None
        rain_sum = round(sum(buckets["rains"]), 1) if buckets["rains"] else None
        wind_deg = None
        if buckets["dirs"]:
            # Direction at peak wind hour
            wind_deg = max(buckets["dirs"], key=lambda x: x[0])[1]
        windows[key_pair] = {
            "m_code": m_code,
            "a_code": a_code,
            "wind": wind_max,
            "gust": gust_max,
            "rain": rain_sum,
            "wind_deg": wind_deg,
            "has_wdir": buckets["has_wdir"],
        }
    return windows


def read_meteofrance_local_data(region_key=None):
    """Reads local Météo-France CSV files from cartes_alertes (cached in memory)."""
    csv_dir = get_cartes_dir()
    cache_key = (csv_dir, region_key)
    if cache_key in _MF_CSV_CACHE:
        return _MF_CSV_CACHE[cache_key]

    mf_data = {}
    if not os.path.exists(csv_dir):
        return mf_data

    import csv
    import math

    all_daily = [
        f for f in os.listdir(csv_dir)
        if f.startswith("meteofrance_daily_forecast") and f.endswith(".csv") and not f.endswith("_NEW.csv")
    ]
    if not all_daily:
        return mf_data

    # Order oldest->newest so freshest CSV wins; if region_key given, prioritize national base + target zone
    all_daily.sort(key=lambda fn: os.path.getmtime(os.path.join(csv_dir, fn)))
    if region_key is not None:
        ordered_daily = []
        if "meteofrance_daily_forecast.csv" in all_daily:
            ordered_daily.append("meteofrance_daily_forecast.csv")
        if region_key:
            reg_csv = f"meteofrance_daily_forecast_{region_key}.csv"
            if reg_csv in all_daily:
                ordered_daily.append(reg_csv)
        if not ordered_daily:
            ordered_daily = all_daily
    else:
        ordered_daily = all_daily

    hourly_files = [f.replace("meteofrance_daily_forecast", "meteofrance_hourly_forecast") for f in ordered_daily]
    hourly_windows = _load_hourly_windows(csv_dir, hourly_files)

    for fname in ordered_daily:
        try:
            with open(os.path.join(csv_dir, fname), "r", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f, delimiter=";")
                for row in reader:
                    cname = normalize_city(row.get("Ville", ""))
                    try:
                        lat_val = float(row.get("Latitude", 0))
                        lon_val = float(row.get("Longitude", 0))
                    except (ValueError, TypeError):
                        lat_val, lon_val = 0, 0
                    coord_key = f"{round(lat_val, 2)}_{round(lon_val, 2)}"

                    date_str = (row.get("Date") or "").strip()
                    if not date_str:
                        continue
                    try:
                        tmin = int(math.floor(float(row.get("temperature_2m_min", 0)) + 0.5))
                        tmax = int(math.floor(float(row.get("temperature_2m_max", 0)) + 0.5))
                        code = int(row.get("weathercode", 0))
                        label = (row.get("Temps_Label") or "").strip().upper()
                    except (ValueError, TypeError):
                        continue

                    hw = hourly_windows.get((coord_key, date_str)) or hourly_windows.get((cname, date_str)) or {}
                    m_code = hw.get("m_code")
                    a_code = hw.get("a_code")
                    entry = {
                        "tmin": tmin,
                        "tmax": tmax,
                        "code": code,
                        "label": label,
                        "morning_code": m_code,
                        "morning_label": MF_CAT_LABELS.get(m_code, "") if m_code is not None else "",
                        "afternoon_code": a_code,
                        "afternoon_label": MF_CAT_LABELS.get(a_code, "") if a_code is not None else "",
                        "wind": hw.get("wind") if hw.get("has_wdir") else None,
                        "gust": hw.get("gust") if hw.get("has_wdir") else None,
                        "wind_deg": hw.get("wind_deg") if hw.get("has_wdir") else None,
                        "rain": hw.get("rain") if hw.get("has_wdir") else None,
                    }
                    mf_data.setdefault(coord_key, {})[date_str] = entry
                    if cname:
                        mf_data.setdefault(cname, {})[date_str] = entry
        except Exception:
            pass
    _MF_CSV_CACHE[cache_key] = mf_data
    return mf_data


def _parse_mf_forecast_to_days(mf_json):
    """Convert raw Météo-France Token 0 forecast JSON into {DD/MM/YYYY: day_dict} in Europe/Paris."""
    import math
    if not mf_json or "properties" not in mf_json:
        return {}
    prop = mf_json["properties"]
    forecasts = prop.get("forecast", [])
    daily_forecasts = prop.get("daily_forecast", [])
    paris_tz = ZoneInfo("Europe/Paris") if ZoneInfo else None
    utc_tz = ZoneInfo("UTC") if ZoneInfo else None

    hourly_by_date = {}
    for item in forecasts:
        raw_time = item.get("time", "")
        if not raw_time:
            continue
        is_utc = raw_time.endswith("Z")
        try:
            dt = datetime.datetime.fromisoformat(raw_time.replace("Z", "").split(".")[0])
            if is_utc and utc_tz and paris_tz:
                dt = dt.replace(tzinfo=utc_tz).astimezone(paris_tz).replace(tzinfo=None)
        except Exception:
            continue
        date_str = dt.strftime("%d/%m/%Y")
        bucket = hourly_by_date.setdefault(date_str, {
            "morning": [], "afternoon": [], "noon_codes": [], "temps": [],
            "winds": [], "gusts": [], "dirs": [], "rains": []
        })
        code = _map_mf_icon(item.get("weather_icon", "p1j"))
        if dt.hour in (8, 9, 10):
            bucket["morning"].append(code)
        elif dt.hour in (14, 15, 16):
            bucket["afternoon"].append(code)
        if 11 <= dt.hour <= 13:
            bucket["noon_codes"].append(code)
        if item.get("T") is not None:
            bucket["temps"].append(float(item["T"]))
        ws_ms = float(item.get("wind_speed") or 0)
        wg_ms = float(item.get("wind_speed_gust") or 0)
        ws_kmh = ws_ms * 3.6
        wg_kmh = wg_ms * 3.6
        bucket["winds"].append(ws_kmh)
        bucket["gusts"].append(wg_kmh)
        if item.get("wind_direction") is not None:
            bucket["dirs"].append((ws_kmh, float(item["wind_direction"])))
        bucket["rains"].append(float(item.get("rain_1h") or 0))

    days_map = {}
    for df in daily_forecasts:
        raw_d = df.get("time", "").split("T")[0]
        if not raw_d:
            continue
        try:
            dt_d = datetime.datetime.strptime(raw_d, "%Y-%m-%d")
        except ValueError:
            continue
        date_str = dt_d.strftime("%d/%m/%Y")
        hb = hourly_by_date.get(date_str, {})
        tmin_val = df.get("T_min")
        tmax_val = df.get("T_max")
        if tmin_val is None and hb.get("temps"):
            tmin_val = min(hb["temps"])
        if tmax_val is None and hb.get("temps"):
            tmax_val = max(hb["temps"])
        if tmin_val is None or tmax_val is None:
            continue
        tmin = int(math.floor(float(tmin_val) + 0.5))
        tmax = int(math.floor(float(tmax_val) + 0.5))
        daily_code = _map_mf_icon(df.get("daily_weather_icon", "p1j"))
        m_code = _compute_window_mf_code(hb.get("morning", []))
        a_code = _compute_window_mf_code(hb.get("afternoon", []))
        if m_code is None:
            m_code = daily_code
        if a_code is None:
            a_code = daily_code
        code = hb["noon_codes"][0] if hb.get("noon_codes") else daily_code
        winds = hb.get("winds", [])
        gusts = hb.get("gusts", [])
        wind = int(round(max(winds) / 5.0) * 5) if winds else 15
        gust = int(round(max(gusts) / 5.0) * 5) if gusts else 0
        wind_deg = max(hb["dirs"], key=lambda x: x[0])[1] if hb.get("dirs") else None
        p24 = df.get("total_precipitation_24h")
        rain = round(float(p24), 1) if p24 is not None else round(sum(hb.get("rains", [])), 1)
        t_sea = df.get("T_sea")
        days_map[date_str] = {
            "tmin": tmin,
            "tmax": tmax,
            "code": code,
            "label": MF_CAT_LABELS.get(code, "SOLEIL"),
            "morning_code": m_code,
            "morning_label": MF_CAT_LABELS.get(m_code, ""),
            "afternoon_code": a_code,
            "afternoon_label": MF_CAT_LABELS.get(a_code, ""),
            "wind": wind,
            "gust": gust,
            "wind_deg": wind_deg,
            "rain": rain,
            "t_sea": float(t_sea) if t_sea is not None else None,
        }
    return days_map


def _fetch_mf_city_all_days(lat, lon):
    """Fetch and cache all days for a location via Météo-France Token 0 API (zero Open-Meteo)."""
    coord_key = f"{round(float(lat), 2)}_{round(float(lon), 2)}"
    if coord_key in _MF_CITY_CACHE:
        return _MF_CITY_CACHE[coord_key]
    import time
    for attempt in range(2):
        token = _get_mf_token(force_refresh=(attempt > 0))
        if not token:
            continue
        cb = int(time.time() * 1000)
        url = f"https://rwg.meteofrance.com/internet2018client/2.0/forecast?lat={lat}&lon={lon}&token={token}&_={cb}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"})
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                mf_json = json.loads(resp.read().decode("utf-8"))
            parsed = _parse_mf_forecast_to_days(mf_json)
            if parsed:
                _MF_CITY_CACHE[coord_key] = parsed
                return parsed
        except urllib.error.HTTPError as e:
            if e.code in (401, 403) and attempt == 0:
                continue
        except Exception:
            pass
    _MF_CITY_CACHE[coord_key] = {}
    return {}


def _classify_code(code, source="wmo"):
    """Normalize MF internal codes (0..12) and Open-Meteo WMO codes (0..99) into sky categories."""
    if code is None:
        return "sunny"
    if source == "mf":
        if code in (10, 11):
            return "storm"
        if code == 9:
            return "snow"
        if code in (6, 7, 8):
            return "rain"
        if code == 12:
            return "fog"
        if code in (2, 3, 4):
            return "cloudy"
        return "sunny"
    # WMO codes
    if code >= 95:
        return "storm"
    if code in (71, 73, 75, 77, 85, 86):
        return "snow"
    if code in (51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82):
        return "rain"
    if code in (45, 48):
        return "fog"
    if code in (2, 3):
        return "cloudy"
    return "sunny"


def classify_weather(s):
    """Classify a weather struct dict into ('storm'|'snow'|'rain'|'fog'|'cloudy'|'sunny')."""
    src = s.get("code_source", "wmo")
    cats = [_classify_code(s.get("code", 0), src)]
    if src == "mf":
        if s.get("morning_code") is not None:
            cats.append(_classify_code(s["morning_code"], "mf"))
        if s.get("afternoon_code") is not None:
            cats.append(_classify_code(s["afternoon_code"], "mf"))
    for prio in ("storm", "snow", "rain", "fog", "cloudy", "sunny"):
        if prio in cats:
            return prio
    return "sunny"


def fetch_weather_struct(cities, day_offset, region_key=None):
    """Fetch 100% Météo-France Token 0 weather struct (local CSVs first, cached MF Token 0 API for missing cities/wind)."""
    if not cities:
        return []
    selected = []
    for c in cities:
        if not isinstance(c, dict) or "lat" not in c or "lon" not in c:
            continue
        try:
            lat_f, lon_f = float(c["lat"]), float(c["lon"])
        except (ValueError, TypeError):
            continue
        if 40.5 <= lat_f <= 52.0 and -6.0 <= lon_f <= 10.5:
            selected.append(c)
    if not selected:
        return []

    mf_data = read_meteofrance_local_data(region_key=region_key)
    target_date = paris_today() + datetime.timedelta(days=day_offset)
    target_date_str = target_date.strftime("%d/%m/%Y")
    results_list = []

    for city in selected:
        cname = normalize_city(city["name"])
        try:
            lat_val = float(city["lat"])
            lon_val = float(city["lon"])
        except (ValueError, TypeError):
            continue
        coord_key = f"{round(lat_val, 2)}_{round(lon_val, 2)}"

        csv_item = None
        if coord_key in mf_data and target_date_str in mf_data[coord_key]:
            csv_item = mf_data[coord_key][target_date_str]
        elif cname in mf_data and target_date_str in mf_data[cname]:
            csv_item = mf_data[cname][target_date_str]

        # If not in local CSV or missing wind/direction from CSV, query cached MF Token 0 API (once per city for all days)
        api_item = None
        if not csv_item or csv_item.get("wind") is None or csv_item.get("wind_deg") is None:
            api_days = _fetch_mf_city_all_days(lat_val, lon_val)
            api_item = api_days.get(target_date_str)

        # Last-resort local CSV proximity match (<= ~15 km) if API unavailable
        if not csv_item and not api_item:
            closest_mf = None
            min_dist = 0.15
            for mf_key, dates in mf_data.items():
                if "_" in mf_key and target_date_str in dates:
                    try:
                        mlat, mlon = map(float, mf_key.split("_"))
                        dist = ((lat_val - mlat) ** 2 + (lon_val - mlon) ** 2) ** 0.5
                        if dist < min_dist:
                            min_dist = dist
                            closest_mf = mf_key
                    except ValueError:
                        pass
            if closest_mf:
                csv_item = mf_data[closest_mf][target_date_str]

        base = csv_item or api_item
        if not base:
            continue

        # Merge: CSV temperatures/pictos (exact map match) + MF Token 0 wind/gust/dir/rain/t_sea
        wind = base.get("wind") if base.get("wind") is not None else (api_item.get("wind") if api_item else 15)
        gust = base.get("gust") if base.get("gust") is not None else (api_item.get("gust") if api_item else 0)
        wind_deg = base.get("wind_deg") if base.get("wind_deg") is not None else (api_item.get("wind_deg") if api_item else None)
        rain = base.get("rain") if base.get("rain") is not None else (api_item.get("rain") if api_item else 0.0)
        t_sea = api_item.get("t_sea") if api_item else None

        results_list.append({
            "city": city["name"],
            "tmin": base["tmin"],
            "tmax": base["tmax"],
            "wind": wind if wind is not None else 15,
            "gust": gust if gust is not None else 0,
            "wind_deg": wind_deg,
            "code": base["code"],
            "code_source": "mf",
            "label": base.get("label", ""),
            "morning_code": base.get("morning_code"),
            "morning_label": base.get("morning_label", ""),
            "afternoon_code": base.get("afternoon_code"),
            "afternoon_label": base.get("afternoon_label", ""),
            "rain": rain if rain is not None else 0.0,
            "t_sea": t_sea,
        })
    return results_list


def format_raw_weather_from_struct(struct):
    """Format weather struct list into prompt-ready lines."""
    lines = []
    for s in struct:
        gust_str = f", Rafales {s.get('gust', s['wind'])} km/h" if s.get('gust', 0) >= 40 else ""
        if s.get("morning_label") and s.get("afternoon_label"):
            lbl_str = f"Matin MF : {s['morning_label']}, Après-midi MF : {s['afternoon_label']}, "
        elif s.get("label"):
            lbl_str = f"Temps officiel Météo-France : {s['label']}, "
        else:
            lbl_str = ""
        wind_dir = deg_to_compass(s.get('wind_deg'))
        lines.append(
            f"- {s['city']} : {lbl_str}Min {s['tmin']}°C, Max {s['tmax']}°C, "
            f"Vent {s['wind']} km/h ({wind_dir}){gust_str}"
        )
    return "\n".join(lines)


def fetch_raw_weather(cities, day_offset, region_key=None):
    """Fetch real weather data formatted as string from Météo-France / Open-Meteo."""
    return format_raw_weather_from_struct(fetch_weather_struct(cities, day_offset, region_key=region_key))


def extract_xml_tag(text, tag):
    if not text or not isinstance(text, str):
        return ""
    # Remove markdown code blocks first to make matching clean
    clean_text = re.sub(r'```[a-zA-Z]*\n', '', text)
    clean_text = clean_text.replace('```', '')
    match = re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", clean_text, re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    # Second chance if closing tag was truncated
    match_open = re.search(rf"<{tag}[^>]*>(.*)$", clean_text, re.DOTALL | re.IGNORECASE)
    return match_open.group(1).strip() if match_open else ""


def _run_vision_call(api_key, client_name, period_label, prompt, imgs, recon_tag, text_tag, fallback_text, header_label, recon_lines):
    """Run one Vision AI call with 1 retry on short/missing tag, falling back cleanly if needed."""
    last_err = None
    for attempt in range(2):
        try:
            print(f"[{client_name}] Calling Vision AI ({OPENROUTER_VISION_MODEL}) for {period_label}" + (" (retry)..." if attempt else "..."))
            res = call_openrouter(api_key, prompt, images=imgs)
            recon = extract_xml_tag(res, recon_tag)
            txt = extract_xml_tag(res, text_tag)
            if len(txt.strip().split()) >= 20:
                recon_lines.append(f"{header_label} :\n{recon}")
                return txt
            snippet = (res or "").replace("\n", " ")[:200]
            last_err = ValueError(f"Balise <{text_tag}> absente ou trop courte (raw={snippet!r})")
            print(f"Warning [{period_label}]: {last_err}")
        except Exception as e:
            last_err = e
            print(f"Error calling AI for {period_label}: {e}")
    print(f"Fallback [{period_label}] utilisé après échec : {last_err}")
    recon_lines.append(f"{header_label} :\n(Échec analyse IA)")
    return fallback_text


def call_openrouter(api_key, prompt, images=None):
    """Call OpenRouter API with the given prompt and optional multimodal images (with Vision fallback chain)."""
    has_images = bool(images and any(images))
    if has_images:
        valid_images = [img for img in images if img]
        models_to_try = [OPENROUTER_VISION_MODEL] + [m for m in OPENROUTER_VISION_FALLBACKS if m != OPENROUTER_VISION_MODEL]
        content_list = [{"type": "text", "text": prompt}]
        for img_url in valid_images:
            content_list.append({"type": "image_url", "image_url": {"url": img_url}})
        messages = [{"role": "user", "content": content_list}]
        print(f"   [Mode Visio Actif 👁️] Envoi de {len(valid_images)} cartes HD Météo-France au modèle Vision : {models_to_try[0]}")
    else:
        models_to_try = [OPENROUTER_MODEL]
        messages = [{"role": "user", "content": prompt}]

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://cnews.weather.local",
        "X-Title": "CNews Bulletin Météo",
    }

    last_err = None
    for idx, model in enumerate(models_to_try):
        payload_dict = {
            "model": model,
            "messages": messages,
            "max_tokens": 6000 if has_images else 4000,
        }
        # Si modèle de raisonnement OpenAI (Terra / GPT / o1 / o3) en texte seul
        if not has_images and any(k in model.lower() for k in ["terra", "o1", "o3", "gpt-5", "gpt-6"]):
            effort = os.environ.get("REASONING_EFFORT", "medium")
            payload_dict["reasoning"] = {"effort": effort}
            print(f"   [Terra Rédaction 🧠] Raisonnement activé : effort = {effort}")
        else:
            if has_images and "gemini-3" in model.lower():
                payload_dict["reasoning"] = {"effort": "low"}
            payload_dict["temperature"] = 0.5

        payload = json.dumps(payload_dict).encode("utf-8")
        req = urllib.request.Request(OPENROUTER_API_URL, data=payload, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                result = json.loads(resp.read().decode("utf-8"))
                return result["choices"][0]["message"]["content"]
        except urllib.error.HTTPError as e:
            err_body = ""
            try:
                err_body = e.read().decode("utf-8", errors="ignore")[:300]
            except Exception:
                pass
            last_err = RuntimeError(f"HTTP {e.code} ({model}): {err_body or e.reason}")
            if idx + 1 < len(models_to_try) and e.code in (400, 404, 429, 500, 502, 503, 504):
                print(f"   [Vision Fallback] {model} échoué ({e.code}), essai avec {models_to_try[idx + 1]}...")
                continue
            raise last_err
        except Exception as e:
            last_err = e
            if idx + 1 < len(models_to_try):
                print(f"   [Vision Fallback] {model} échoué ({e}), essai avec {models_to_try[idx + 1]}...")
                continue
            raise
    raise last_err


def generate_local_fallback_texts(client_name, cities, day_offset, region_key=None, structs_by_day=None):
    """Générateur de secours local et déterministe basé sur Météo-France / Open-Meteo et les dates exactes."""
    today = paris_today()
    d1 = today + datetime.timedelta(days=day_offset)
    d2 = today + datetime.timedelta(days=day_offset + 1)
    d3 = today + datetime.timedelta(days=day_offset + 2)
    d4 = today + datetime.timedelta(days=day_offset + 3)
    d5 = today + datetime.timedelta(days=day_offset + 4)

    if structs_by_day is not None:
        j1_struct = structs_by_day.get(0, [])
        j2_struct = structs_by_day.get(1, [])
        j3_struct = structs_by_day.get(2, [])
        j4_struct = structs_by_day.get(3, [])
        j5_struct = structs_by_day.get(4, [])
    else:
        j1_struct = fetch_weather_struct(cities, day_offset, region_key=region_key)
        j2_struct = fetch_weather_struct(cities, day_offset + 1, region_key=region_key)
        j3_struct = fetch_weather_struct(cities, day_offset + 2, region_key=region_key)
        j4_struct = fetch_weather_struct(cities, day_offset + 3, region_key=region_key)
        j5_struct = fetch_weather_struct(cities, day_offset + 4, region_key=region_key)

    wd1 = FRENCH_WEEKDAYS[d1.weekday()]
    wd2 = FRENCH_WEEKDAYS[d2.weekday()]

    date_j1 = french_date(d1, include_year=True)
    date_j2 = french_date(d2, include_year=False)
    date_j3 = french_date(d3, include_year=False)
    date_j4 = french_date(d4, include_year=False)
    date_j5 = french_date(d5, include_year=False)

    import random
    def format_min_list(struct):
        if not struct:
            return "des températures matinales douces"
        sampled = random.sample(struct, min(5, len(struct)))
        return ", ".join(f"{s['tmin']}°C à {s['city']}" for s in sampled)

    def format_max_list(struct):
        if not struct:
            return "des températures maximales estivales"
        sampled = random.sample(struct, min(5, len(struct)))
        return ", ".join(f"{s['tmax']}°C à {s['city']}" for s in sampled)

    # Déterminer la situation synoptique générale depuis les codes météo J1 (MF & WMO unifiés)
    avg_max_j1 = sum(s['tmax'] for s in j1_struct) / len(j1_struct) if j1_struct else 15
    cats_j1 = [classify_weather(s) for s in j1_struct]
    has_storm_j1 = "storm" in cats_j1
    has_snow_j1 = "snow" in cats_j1 or any(s.get('rain', 0.0) > 0 and s.get('tmax', 10) <= 1 for s in j1_struct)
    has_rain_j1 = "rain" in cats_j1 or any(s.get('rain', 0.0) > 1.0 for s in j1_struct)
    has_fog_j1 = "fog" in cats_j1
    is_cloudy_j1 = cats_j1.count("cloudy") > len(cats_j1) / 2 if cats_j1 else False

    if has_storm_j1:
        synop = "déstabilisation d'une masse d'air sous l'effet d'une hausse de l'instabilité"
        ambiance_matin = "lourde et instable au lever du jour, avec des nuages bourgeonnants"
        ambiance_aprem = "un ciel chaotique devenant menaçant avec le déclenchement d'averses orageuses localement fortes"
    elif has_snow_j1:
        synop = "descente d'air froid accompagnée de précipitations hivernales"
        ambiance_matin = "froide et hivernale au lever du jour, avec des chaussées localement glissantes"
        ambiance_aprem = "un ciel très nuageux à couvert accompagné de giboulées ou de flocons"
    elif has_rain_j1:
        synop = "circulation d'un flux océanique perturbé et humide"
        ambiance_matin = "grise et humide, marquée par des nuages bas et des passages pluvieux"
        ambiance_aprem = "un ciel dominé par des passages nuageux denses accompagnés d'averses éparses"
    elif has_fog_j1:
        synop = "conditions anticycloniques calmes favorisant les grisailles matinales"
        ambiance_matin = "brumeuse au lever du jour avec des bancs de brouillard locaux"
        ambiance_aprem = "un ciel progressivement plus lumineux après la dissipation des brumes"
    elif avg_max_j1 >= 30:
        synop = "poussée d'une dorsale anticyclonique advectant une masse d'air très chaude"
        ambiance_matin = "déjà douce au lever du jour sous un soleil prédominant"
        ambiance_aprem = "un ensoleillement généreux sous une forte chaleur"
    elif avg_max_j1 >= 24:
        synop = "installation de conditions anticycloniques assurant un temps sec et lumineux"
        ambiance_matin = "douce et agréable au lever du jour"
        ambiance_aprem = "un soleil généreux avec des températures chaudes mais sans excès"
    elif is_cloudy_j1:
        synop = "maintien d'une couverture nuageuse dominante dans une masse d'air calme"
        ambiance_matin = "nuageuse dès le lever du jour, dans une atmosphère fraîche"
        ambiance_aprem = "un ciel partagé entre nuages nombreux et quelques timides éclaircies"
    elif avg_max_j1 <= 8:
        synop = "maintien d'une masse d'air froide et sèche sous influence anticyclonique"
        ambiance_matin = "froide et piquante au lever du jour avec des gelées locales"
        ambiance_aprem = "un temps sec et frais malgré quelques éclaircies"
    else:
        synop = "influence anticyclonique calme assurant un temps sec et de saison"
        ambiance_matin = "calme et fraîche après la dissipation des rares brumes matinales"
        ambiance_aprem = "un ciel lumineux partagé entre éclaircies et passages nuageux inoffensifs"

    def get_clean_region_name(cname):
        c = cname.strip().upper()
        if "ROCHELLE" in c or "NAQ" in c:
            return "en Charente-Maritime et sur le littoral"
        if "NORD" in c or "6" in c or "MONA" in c:
            return "sur les Hauts-de-France"
        if "NORMANDIE" in c or "SEINE" in c:
            return "sur la Normandie"
        if "BRETAGNE" in c or "BREIZH" in c:
            return "sur la Bretagne"
        if "PACA" in c or "AZUR" in c or "PROVENCE" in c:
            return "sur la Côte d'Azur et la Provence"
        if "AUVERGNE" in c or "RHONE" in c:
            return "sur l'Auvergne-Rhône-Alpes"
        if "BOURGOGNE" in c or "FRANCHE" in c:
            return "sur la Bourgogne-Franche-Comté"
        if "GRAND EST" in c or "ALSACE" in c:
            return "sur le Grand Est"
        if "ILE-DE-FRANCE" in c or "PARIS" in c:
            return "sur l'Île-de-France"
        if "OCCITANIE" in c:
            return "sur l'Occitanie"
        if "CORSE" in c:
            return "sur la Corse"
        if "PAYS DE LA LOIRE" in c:
            return "sur les Pays de la Loire"
        if "CENTRE" in c:
            return "sur le Centre-Val de Loire"
        return "sur la région"

    region_label = get_clean_region_name(client_name)
    min_val_str = f"{int(round(min(s['tmin'] for s in j1_struct)))}°C" if j1_struct else "6°C"
    max_val_str = f"{int(round(max(s['tmax'] for s in j1_struct)))}°C" if j1_struct else "14°C"
    max_wind_j1 = max((s.get('wind', 15) for s in j1_struct), default=15)
    max_gust_j1 = max((s.get('gust', 20) for s in j1_struct), default=20)
    wind_dir_j1 = deg_to_compass(next((s.get('wind_deg') for s in j1_struct if s.get('wind_deg') is not None), None))

    if has_storm_j1:
        essential_sky = "Un temps lourd et instable domine avec un risque d'orages localement forts"
        summary_lancement = f"⚡ TEMPS LOURD ET INSTABLE : Des averses orageuses parfois fortes sont attendues ce {wd1} sur la région, avec des températures évoluant de {min_val_str} le matin jusqu'à {max_val_str} l'après-midi."
        last_sentence_morning = "L'atmosphère devient rapidement instable avec des nuages menaçants et des averses orageuses."
    elif has_snow_j1:
        essential_sky = "Un temps froid accompagné de précipitations hivernales concerne la région"
        summary_lancement = f"❄️ TEMPS FROID ET HIVERNAL : Des précipitations parfois neigeuses sont attendues ce {wd1} sur la région, avec des températures comprises entre {min_val_str} et {max_val_str}."
        last_sentence_morning = "La prudence reste de mise sur les chaussées avec un risque local de flocons ou de verglas."
    elif has_rain_j1:
        essential_sky = "Un passage pluvieux et nuageux traverse le secteur au fil de la journée"
        summary_lancement = f"🌧️ PASSAGE PLUVIEUX ET NUAGEUX : Des précipitations et des averses traversent la région ce {wd1}, avec des températures évoluant de {min_val_str} le matin jusqu'à {max_val_str} l'après-midi."
        last_sentence_morning = "Des passages nuageux denses et des averses régulières arrosent le secteur au fil de la matinée."
    elif avg_max_j1 >= 30:
        essential_sky = "Un grand soleil et une forte chaleur s'imposent"
        summary_lancement = f"☀️ SOLEIL ET FORTE CHALEUR : Un ciel très ensoleillé s'impose ce {wd1} sur la région, avec des maximales grimpant jusqu'à {max_val_str}."
        last_sentence_morning = "La matinée se poursuit sous un ensoleillement en progression constante."
    elif is_cloudy_j1:
        essential_sky = "Un ciel souvent chargé domine avec de courtes éclaircies"
        summary_lancement = f"☁️ CIEL NUAGEUX : Les nuages dominent ce {wd1} sur la région, avec des températures évoluant de {min_val_str} le matin à {max_val_str} l'après-midi."
        last_sentence_morning = "Les nuages restent nombreux jusqu'à la mi-journée malgré de discrètes trouées."
    else:
        essential_sky = "Un temps calme et partagé entre nuages et éclaircies prédomine"
        summary_lancement = f"🌤️ TEMPS CALME : Un temps calme et sec prédomine ce {wd1} sur la région, avec des températures évoluant de {min_val_str} le matin jusqu'à {max_val_str} l'après-midi."
        last_sentence_morning = "La matinée se poursuit dans une atmosphère calme avec de belles éclaircies."

    wind_sentence_j1 = (
        f"Le vent de {wind_dir_j1.replace('secteur ', '')} souffle fort avec des rafales atteignant {max_gust_j1} km/h."
        if max_gust_j1 >= 50
        else f"Le vent de {wind_dir_j1.replace('secteur ', '')} reste modéré autour de {max_wind_j1} km/h."
    )
    evening_sentence_j1 = (
        "En soirée, les averses ou nuages restent encore présents avec un vent sensible."
        if (has_rain_j1 or has_storm_j1 or has_snow_j1)
        else "En soirée, le temps demeure calme et sec avec des températures en baisse progressive."
    )

    today_summary = (
        f"🌤️ L'ESSENTIEL DE CE {wd1.upper()} : {essential_sky} {region_label}. "
        f"Au lever du jour, les températures minimales descendent jusqu'à {min_val_str}, "
        f"avant d'atteindre {max_val_str} sous abri au cours de l'après-midi. "
        f"{wind_sentence_j1}"
    )

    summary_morning = (
        f"Ce {wd1} matin, le réveil se fait dans une ambiance {ambiance_matin}. "
        f"Les températures au lever du jour s'échelonnent avec {format_min_list(j1_struct)}. "
        f"{wind_sentence_j1} "
        f"{last_sentence_morning}"
    )

    summary_afternoon = (
        f"L'après-midi, le temps est marqué par {ambiance_aprem}. "
        f"Le thermomètre affiche des maximales atteignant {format_max_list(j1_struct)}. "
        f"{wind_sentence_j1} "
        f"{evening_sentence_j1}"
    )

    cats_j2 = [classify_weather(s) for s in j2_struct]
    has_storm_j2 = "storm" in cats_j2
    has_snow_j2 = "snow" in cats_j2 or any(s.get('rain', 0.0) > 0 and s.get('tmax', 10) <= 1 for s in j2_struct)
    has_rain_j2 = "rain" in cats_j2 or any(s.get('rain', 0.0) > 1.0 for s in j2_struct)
    is_cloudy_j2 = cats_j2.count("cloudy") > len(cats_j2) / 2 if cats_j2 else False
    max_gust_j2 = max((s.get('gust', 20) for s in j2_struct), default=20)
    wind_dir_j2 = deg_to_compass(next((s.get('wind_deg') for s in j2_struct if s.get('wind_deg') is not None), None))
    wind_j2_txt = (
        f"Le vent de {wind_dir_j2.replace('secteur ', '')} reste soutenu avec des rafales jusqu'à {max_gust_j2} km/h."
        if max_gust_j2 >= 45
        else f"Les vents restent faibles à modérés ({wind_dir_j2})."
    )

    if has_storm_j2:
        j2_sky_am = "un ciel instable et menaçant avec un risque d'averses orageuses"
        j2_sky_pm = "des averses parfois orageuses dominent dans une ambiance lourde"
        j2_lancement_desc = "un temps instable et orageux"
    elif has_snow_j2:
        j2_sky_am = "un ciel couvert et froid avec un risque de flocons"
        j2_sky_pm = "les précipitations hivernales et les nuages persistent"
        j2_lancement_desc = "un temps froid avec un risque neigeux"
    elif has_rain_j2:
        j2_sky_am = "un ciel très nuageux accompagné de pluies ou d'averses"
        j2_sky_pm = "des passages nuageux denses et des averses éparses persistent"
        j2_lancement_desc = "un temps humide et perturbé avec des averses"
    elif is_cloudy_j2:
        j2_sky_am = "un ciel majoritairement nuageux avec de rares trouées"
        j2_sky_pm = "les nuages restent nombreux malgré quelques éclaircies"
        j2_lancement_desc = "un ciel nuageux mais globalement sec"
    else:
        j2_sky_am = "un ciel calme et lumineux après dissipation des brumes"
        j2_sky_pm = "de belles éclaircies s'imposent malgré quelques passages nuageux"
        j2_lancement_desc = "un temps calme et lumineux"

    summary_morning2 = (
        f"Ce {wd2} matin ({date_j2}), la journée débute sous {j2_sky_am}. "
        f"Les températures matinales affichent {format_min_list(j2_struct)}. "
        f"{wind_j2_txt}"
    )

    summary_afternoon2 = (
        f"L'après-midi du {date_j2}, {j2_sky_pm}. "
        f"Les températures maximales évoluent vers {format_max_list(j2_struct)}. "
        f"{wind_j2_txt}"
    )

    def get_trend_line(date_str, struct):
        if not struct:
            return f"▶ {date_str} : Temps calme et de saison. Minimales vers 6°C. Maximales atteignant 12°C. Vent modéré."
        tmin = min(s['tmin'] for s in struct)
        tmax = max(s['tmax'] for s in struct)
        cats = [classify_weather(s) for s in struct]
        max_gust = max((s.get('gust', 0) for s in struct), default=0)
        gust_info = f" Attention aux rafales de vent atteignant {max_gust} km/h." if max_gust >= 40 else " Le vent souffle de manière modérée."
        if "storm" in cats:
            desc = "Temps instable avec des passages d'averses orageuses."
        elif "snow" in cats:
            desc = "Temps froid avec un risque d'averses neigeuses ou de flocons."
        elif "rain" in cats or any(s.get('rain', 0.0) > 1.0 for s in struct):
            desc = "Ciel nuageux à couvert avec des pluies ou averses éparses."
        elif "fog" in cats:
            desc = "Brumes ou brouillards matinaux suivis d'éclaircies."
        elif "cloudy" in cats and cats.count("cloudy") > len(cats) / 2:
            desc = "Ciel souvent nuageux avec quelques éclaircies."
        elif tmax >= 32:
            desc = "Poursuite d'une forte chaleur sous un soleil généreux."
        else:
            desc = "Temps calme, sec et largement lumineux."
        return (
            f"▶ {date_str} : {desc} "
            f"Au lever du jour, les températures minimales oscillent autour de {tmin}°C. "
            f"L'après-midi, le mercure grimpe jusqu'à {tmax}°C sous abri.{gust_info}"
        )

    forecast_raw = (
        f"📉 Tendance – 3 jours suivants ({date_j3} au {date_j5})\n\n"
        f"{get_trend_line(date_j3, j3_struct)}\n\n"
        f"{get_trend_line(date_j4, j4_struct)}\n\n"
        f"{get_trend_line(date_j5, j5_struct)}"
    )

    max_rain = max((s.get('rain', 0.0) for s in j1_struct), default=0.0)
    max_gust = max_gust_j1
    min_wind = min((s['wind'] for s in j1_struct), default=10)
    max_wind = max((s['wind'] for s in j1_struct), default=20)
    min_tmin = min((s['tmin'] for s in j1_struct), default=10)
    has_snow = has_snow_j1
    has_storm = has_storm_j1
    has_fog = has_fog_j1
    rainy_cities = [s['city'] for s in j1_struct if s.get('rain', 0.0) >= 1.0 or classify_weather(s) == "rain"]

    if avg_max_j1 >= 32 or any(s['tmax'] >= 35 for s in j1_struct):
        vig_warning = f"⚠️ Forte Chaleur : Épisode de forte chaleur marqué sur la région ce {wd1}.\n"
    elif avg_max_j1 <= 0 or any(s['tmin'] <= -5 for s in j1_struct):
        vig_warning = f"⚠️ Grand Froid : Épisode de gel marqué et froid vif sur la région ce {wd1}.\n"
    elif max_gust >= 85:
        vig_warning = f"⚠️ Coup de vent violent : Rafales tempétueuses pouvant atteindre {max_gust} km/h ce {wd1}.\n"
    else:
        vig_warning = ""

    if has_snow:
        pluie_line = f"❄️ Neige & Verglas : Risque de chutes de neige ou flocons ce {wd1}, prudence sur les chaussées glissantes.\n"
    elif max_rain >= 15.0:
        pluie_line = f"🌧️ Pluies & Humidité : Pluies soutenues et régulières ce {wd1} avec des cumuls notables (jusqu'à {max_rain:.1f} mm localement).\n"
    elif max_rain >= 3.0:
        cities_txt = f" notamment vers {', '.join(rainy_cities[:3])}" if rainy_cities else ""
        pluie_line = f"🌧️ Pluies & Humidité : Passages pluvieux ou averses intermittentes ce {wd1}{cities_txt} (cumuls de {max_rain:.1f} mm).\n"
    elif max_rain > 0.0:
        pluie_line = f"🌧️ Pluies & Humidité : Ciel chargé avec faibles ondées ou bruines très localisées ce {wd1} (moins de {max_rain:.1f} mm).\n"
    elif has_rain_j1:
        pluie_line = f"🌧️ Pluies & Humidité : Risque d'averses ou de faibles pluies passagères ce {wd1}.\n"
    else:
        if avg_max_j1 >= 28:
            pluie_line = f"🌧️ Pluies & Humidité : Temps parfaitement sec et ensoleillé sur la région ce {wd1}.\n"
        else:
            pluie_line = f"🌧️ Pluies & Humidité : Temps sec sur l'ensemble du secteur ce {wd1}, aucune précipitation mesurable à prévoir.\n"

    if max_gust >= 80:
        vent_line = f"🌬️ Vent & Rafales : Coup de vent marqué ce {wd1} avec des rafales atteignant {max_gust} km/h sur les zones exposées.\n"
    elif max_gust >= 55:
        vent_line = f"🌬️ Vent & Rafales : Vent modéré à assez fort ce {wd1}, pointes de {max_gust} km/h possibles sous les averses.\n"
    elif max_gust >= 35:
        vent_line = f"🌬️ Vent & Rafales : Vent sensible mais régulier ({min_wind} à {max_wind} km/h, pointes à {max_gust} km/h) ce {wd1}.\n"
    else:
        vent_line = f"🌬️ Vent & Rafales : Vent faible à modéré ({min_wind} à {max_wind} km/h) ce {wd1}. Aucun coup de vent à craindre.\n"

    if has_storm:
        orage_line = f"⚡ Risque Orageux : Risque d'instabilité orageuse locale l'après-midi ou en soirée ce {wd1}.\n"
    else:
        orage_line = f"⚡ Risque Orageux : Ambiance calme et stable, aucun risque orageux à craindre ce {wd1}.\n"

    if min_tmin <= 0:
        visib_line = f"❄️ Gelées & Visibilité : Gelées matinales au lever du jour (jusqu'à {min_tmin}°C) et visibilité localement réduite par des brouillards givrants."
    elif has_fog:
        visib_line = f"🌫️ Brouillards & Visibilité : Bancs de brumes ou brouillards denses à l'aube ce {wd1}, se dissipant en cours de matinée."
    else:
        visib_line = f"🌫️ Brouillards & Visibilité : Visibilité globalement bonne ce {wd1}, rares grisailles matinales très vite dissipées."

    records_raw = f"{vig_warning}{pluie_line}{vent_line}{orage_line}{visib_line}"

    # Mountain text : uniquement pour le client national (Europe 1), calibré selon la saison réelle
    is_national = "EUROPE" in client_name.upper() or "NATIONAL" in client_name.upper()
    if not is_national:
        mountain_text = ""
        mountain_title = ""
    else:
        mountain_title = f"🏔️ MÉTÉO DES MONTAGNES DU {date_j1.upper()}"
        month = d1.month
        if month in [11, 12, 1, 2, 3]:  # Hiver
            alpes_desc = f"Conditions froides et sèches ce {wd1}. Gelées matinales généralisées en altitude, températures maximales fraîches en vallée. Isotherme 0°C oscillant vers 2200m."
            pyrenees_desc = f"Ciel bien dégagé ce {wd1}. Fraîcheur vive sur les sommets avec un vent de crête modéré. Inversion thermique possible en matinée."
            mc_desc = f"Temps lumineux mais piquant ce {wd1}. Brumes matinales dans les creux, journée fraîche et dégagée sur les crêtes."
            vosges_desc = f"Atmosphère vivifiante et ensoleillée ce {wd1}. Gelées blanches au lever du jour, après-midi sèche et calme."
            jura_desc = f"Temps sec et froid ce {wd1}. Beau soleil sur les plateaux après dissipation des grisailles locales."
            corse_desc = f"Beau temps dominant sur le relief corse ce {wd1}, vent d'altitude modéré sur les cols."
        elif month in [9, 10]:  # Automne
            alpes_desc = f"Ambiance fraîche en altitude ce {wd1} avec de belles éclaircies après dissipation des bancs de brume matinaux en vallée. Isotherme 0°C autour de 2800 m, vent faible sur les crêtes."
            pyrenees_desc = f"Soleil prédominant en matinée ce {wd1}, voilé par quelques nuages élevés sans intempérie. Températures douces en piémont et fraîches en haute altitude."
            mc_desc = f"Matinée fraîche avec quelques inversions thermiques ce {wd1}, suivie d'un après-midi lumineux et doux sur les plateaux."
            vosges_desc = f"Temps calme et ensoleillé ce {wd1}. Fraîcheur matinale marquée, douceur agréable l'après-midi."
            jura_desc = f"Belles éclaircies automnales ce {wd1} sur les crêtes et combes après quelques brouillards matinaux."
            corse_desc = f"Temps très agréable et lumineux ce {wd1} sur les massifs insulaires, vent faible à modéré sur les crêtes."
        elif month in [4, 5]:  # Printemps
            alpes_desc = f"Ambiance fraîche en altitude ce {wd1} avec de belles éclaircies après dissipation des brumes matinales en vallée."
            pyrenees_desc = f"Temps lumineux ce {wd1} sur les reliefs, douceur printanière en piémont et fraîcheur sur les sommets."
            mc_desc = f"Matinée fraîche ce {wd1}, suivie d'un après-midi agréable sur les plateaux."
            vosges_desc = f"Temps calme et printanier ce {wd1} sur les crêtes et vallées."
            jura_desc = f"Belles éclaircies printanières ce {wd1} sur les plateaux du Jura."
            corse_desc = f"Temps lumineux et agréable ce {wd1} sur les massifs corses."
        else:  # Été
            alpes_desc = f"Belle luminosité ce {wd1}, ambiance tempérée en altitude avec un faible risque d'ondées isolées en fin de journée sur les reliefs."
            pyrenees_desc = f"Soleil dominant ce {wd1}, cumulus bourgeonnants l'après-midi sur les crêtes frontière."
            mc_desc = f"Temps agréable et ensoleillé ce {wd1}, températures douces sur les plateaux."
            vosges_desc = f"Beau temps estival ce {wd1}, ciel dégagé et vent faible."
            jura_desc = f"Journée lumineuse et calme ce {wd1} sur l'ensemble du massif."
            corse_desc = f"Grand soleil ce {wd1} sur les crêtes comme sur les côtes."

        mountain_text = (
            f"🏔️ Météo montagne\n\n"
            f"    Alpes : {alpes_desc}\n\n"
            f"    Pyrénées : {pyrenees_desc}\n\n"
            f"    Massif central : {mc_desc}\n\n"
            f"    Vosges : {vosges_desc}\n\n"
            f"    Jura : {jura_desc}\n\n"
            f"    Corse : {corse_desc}"
        )

    # Météo Plages et Marine dynamiques calculées à partir des données et de la saison réelles
    coastal_max_t = max((s['tmax'] for s in j1_struct), default=15)
    coastal_min_t = min((s['tmin'] for s in j1_struct), default=8)
    month_j1 = d1.month

    real_sea_vals = [s["t_sea"] for s in j1_struct if s.get("t_sea") is not None]
    real_sea_temp = int(round(sum(real_sea_vals) / len(real_sea_vals))) if real_sea_vals else None

    def _water_temp(base_winter, base_spring, base_summer):
        if real_sea_temp is not None:
            return real_sea_temp
        if month_j1 in (12, 1, 2, 3):
            return base_winter
        if month_j1 in (4, 5, 10, 11):
            return base_spring
        return base_summer

    if max_wind_j1 >= 25:
        sea_state_desc = "Mer peu agitée à agitée au large (vagues 0.8m à 1.3m), prudence sur le littoral"
    elif max_wind_j1 >= 15:
        sea_state_desc = "Mer peu agitée (vagues 0.4m à 0.8m)"
    elif month_j1 in (6, 7, 8, 9) and coastal_max_t >= 20:
        sea_state_desc = "Mer belle et calme (vagues < 0.4m), favorable à la baignade"
    else:
        sea_state_desc = "Mer belle et calme (vagues < 0.4m)"

    gust_str = f" avec rafales atteignant {max_gust_j1} km/h" if max_gust_j1 >= 35 else ""
    beach_icon = "🌧️" if has_rain_j1 else ("☁️" if is_cloudy_j1 else "🌤️")

    if "NORD" in client_name.upper() or "HDF" in client_name.upper() or "RADIO 6" in client_name.upper() or "MONA" in client_name.upper():
        water_t_val = _water_temp(8, 12, min(19, max(16, round(16.5 + (coastal_max_t - 20) * 0.15))))
        beach_text = (
            f"🏖️ MÉTÉO DES PLAGES – CÔTE D’OPALE & CÔTE PICARDE ({date_j1})\n\n"
            f"🌴 Dunkerque / Malo-les-Bains / Bray-Dunes\n"
            f"{beach_icon} {synop.capitalize()} sur la côte. Températures de {coastal_min_t}°C le matin à {coastal_max_t}°C l'après-midi.\n"
            f"🌊 Température de l’eau : {water_t_val}°C à {water_t_val + 1}°C\n\n"
            f"🌴 Le Touquet / Berck / Baie de Somme\n"
            f"{beach_icon} {ambiance_aprem.capitalize()} ce {wd1}. Maximales autour de {coastal_max_t}°C.\n"
            f"🌊 Température de l’eau : {water_t_val + 1}°C"
        )
        marine_text = (
            f"🌊 MÉTÉO MARINE – CÔTE D’OPALE & MER DU NORD ({date_j1})\n\n"
            f"📍 Zones : Dunkerque • Calais • Boulogne-sur-Mer • Le Touquet\n\n"
            f"🌤️ Situation générale : {synop.capitalize()}.\n"
            f"🌬️ Vent : Vent de {wind_dir_j1.replace('secteur ', '')} ({max_wind_j1} km/h{gust_str}) ce {wd1}.\n"
            f"🌊 État de la mer : {sea_state_desc}."
        )
    elif "ROCHELLE" in client_name.upper() or "NAQ" in client_name.upper():
        water_t_val = _water_temp(11, 15, min(24, max(20, round(20.5 + (coastal_max_t - 22) * 0.2))))
        beach_text = (
            f"🏖️ MÉTÉO DES PLAGES – LITTORAL CHARENTAIS ({date_j1})\n\n"
            f"🌴 La Rochelle / Île de Ré / Île d’Oléron\n"
            f"{beach_icon} {synop.capitalize()} sur le littoral charentais ce {wd1}.\n"
            f"🌡️ Températures sur la côte : {coastal_min_t}°C à {coastal_max_t}°C\n"
            f"🌊 Température de l’eau : {water_t_val}°C à {water_t_val + 1}°C\n\n"
            f"🌴 Royan / Côte de Beauté / Rochefort\n"
            f"{beach_icon} {ambiance_aprem.capitalize()} ce {wd1}, maximales autour de {coastal_max_t}°C.\n"
            f"🌊 Température de l’eau : {water_t_val + 1}°C"
        )
        marine_text = (
            f"🌊 MÉTÉO LITTORALE & MARINE – CHARENTE-MARITIME ({date_j1})\n\n"
            f"📍 Zones : La Rochelle • Rochefort • Royan • Pertuis Breton & d'Antioche\n\n"
            f"🌤️ Situation synoptique : {synop.capitalize()}.\n"
            f"🌬️ Vent : Vent de {wind_dir_j1.replace('secteur ', '')} ({max_wind_j1} km/h{gust_str}).\n"
            f"🌊 État de la mer : {sea_state_desc}."
        )
    elif "NORMANDIE" in client_name.upper() or "NOR" in client_name.upper():
        water_t_val = _water_temp(9, 13, min(20, max(16, round(17.0 + (coastal_max_t - 20) * 0.18))))
        beach_text = (
            f"🏖️ MÉTÉO DES PLAGES – CÔTE D’ALBÂTRE & MANCHE ({date_j1})\n\n"
            f"🌴 Le Havre / Deauville / Cabourg\n"
            f"{beach_icon} {synop.capitalize()} ce {wd1}. Températures sur les plages : {coastal_min_t}°C à {coastal_max_t}°C.\n"
            f"🌊 Température de l’eau : {water_t_val}°C à {water_t_val + 1}°C\n\n"
            f"🌴 Dieppe / Fécamp / Cherbourg\n"
            f"{beach_icon} {ambiance_aprem.capitalize()} ce {wd1}, avec des maximales de {coastal_max_t}°C.\n"
            f"🌊 Température de l’eau : {water_t_val}°C"
        )
        marine_text = (
            f"🌊 MÉTÉO MARINE – MANCHE & LITTORAL NORMAND ({date_j1})\n\n"
            f"📍 Zones : Baie de Seine • Le Havre • Fécamp • Dieppe • Cherbourg\n\n"
            f"🌤️ Situation générale : {synop.capitalize()}.\n"
            f"🌬️ Vent : Vent de {wind_dir_j1.replace('secteur ', '')} ({max_wind_j1} km/h{gust_str}) ce {wd1}.\n"
            f"🌊 État de la mer : {sea_state_desc}."
        )
    else:
        beach_text = ""
        marine_text = ""

    trend_cats = [classify_weather(s) for st in (j3_struct, j4_struct, j5_struct) for s in st]
    trend_desc = (
        "un temps souvent perturbé et humide" if ("rain" in trend_cats or "storm" in trend_cats)
        else ("un temps froid et calme" if (j3_struct and max(s['tmax'] for s in j3_struct) <= 10)
              else "un temps calme et globalement lumineux")
    )
    summary_lancement2 = f"🌤️ PRÉVISIONS DU {wd2.upper()} : Poursuite de {j2_lancement_desc} sur la région."
    forecast_lancement = f"📉 ÉVOLUTION DE LA TENDANCE : {trend_desc.capitalize()} pour la suite de la semaine."

    return {
        "todaySummary": today_summary,
        "summaryLancement": summary_lancement,
        "summaryLancement2": summary_lancement2,
        "summaryMorning": summary_morning,
        "summaryAfternoon": summary_afternoon,
        "summaryMorning2": summary_morning2,
        "summaryAfternoon2": summary_afternoon2,
        "forecastRaw": forecast_raw,
        "forecastTextRaw": forecast_raw,
        "forecastLancement": forecast_lancement,
        "recordsRaw": records_raw,
        "mountain": mountain_text,
        "mountainTitle": mountain_title,
        "beach": beach_text,
        "marine": marine_text
    }


def fetch_vigilance_and_national_context(day_offset=1):
    """Runs vigilance skill summary, falling back to fetch_vigilance on GHA/Linux."""
    try:
        import subprocess
        script_path = os.path.join(os.path.expanduser("~"), ".gemini", "config", "skills", "vigilance", "scripts", "get_vigilance_data.py")
        if os.path.exists(script_path):
            res = subprocess.run([sys.executable, script_path], capture_output=True, text=True, timeout=15)
            if res.returncode == 0 and res.stdout:
                out = res.stdout.strip()
                parts = out.split("==================================================")
                if len(parts) >= 3:
                    p1_trend = parts[0].strip()[:1400]
                    p2_bulletin = parts[1].strip()[:1200]
                    p3_raw_vigilance = parts[2].strip()
                    vig_blocks = re.split(r'###\s*Vigilance\s+météo\s+et\s+crues\s+pour', p3_raw_vigilance, flags=re.IGNORECASE)
                    if len(vig_blocks) > 1:
                        target_idx = min(day_offset, 1) + 1
                        target_block = "### Vigilance météo et crues pour" + (vig_blocks[target_idx] if target_idx < len(vig_blocks) else vig_blocks[-1])
                    else:
                        target_block = p3_raw_vigilance[:1800]
                    p3_vigilance = target_block.strip()
                    if day_offset >= 1:
                        return f"=== TENDANCE PROCHAINS JOURS (J+2 à J+7) ===\n{p1_trend}\n\n=== VIGILANCE DÉPARTEMENTALE OFFICIELLE ===\n{p3_vigilance}"
                    return f"=== BULLETIN NATIONAL DU JOUR ===\n{p2_bulletin}\n\n=== VIGILANCE DÉPARTEMENTALE OFFICIELLE ===\n{p3_vigilance}\n\n=== TENDANCE PROCHAINS JOURS (J+2 à J+7) ===\n{p1_trend[:800]}"
                return out[:2800]
        from fetch_vigilance import get_vigilance_summary
        vig = get_vigilance_summary(min(day_offset, 1))
        if vig and vig.get("formatted"):
            return f"=== VIGILANCE DÉPARTEMENTALE OFFICIELLE ===\n{vig.get('day_title', '')}\n{vig['formatted']}"
    except Exception:
        pass
    return "Aucune donnée de vigilance particulière disponible."


def get_client_region_key(client_name):
    """Return canonical region key ('' for national) for CSV/map lookup based on client name."""
    c_clean = (client_name or "").strip().upper()
    if "EUROPE" in c_clean or "NATIONAL" in c_clean:
        return ""
    if any(k in c_clean for k in ["NORD", "RADIO 6", "MONA", "HDF"]):
        return "hdf"
    if "ROCHELLE" in c_clean or "NAQ" in c_clean:
        return "naq"
    if "NORMANDIE" in c_clean:
        return "normandie"
    if "AUVERGNE" in c_clean or "RHONE" in c_clean or "ARA" in c_clean:
        return "ara"
    if "BOURGOGNE" in c_clean or "FRANCHE" in c_clean:
        return "bfc"
    if "BRETAGNE" in c_clean:
        return "bretagne"
    if "CENTRE" in c_clean:
        return "cvl"
    if "CORSE" in c_clean:
        return "corse"
    if "GRAND EST" in c_clean:
        return "grand-est"
    if "ILE-DE-FRANCE" in c_clean or "ÎLE-DE-FRANCE" in c_clean:
        return "ile-de-france"
    if "OCCITANIE" in c_clean:
        return "occitanie"
    if "PAYS DE LA LOIRE" in c_clean:
        return "pdl"
    if "PROVENCE" in c_clean or "AZUR" in c_clean or "PACA" in c_clean:
        return "paca"
    return ""


def get_client_region_prefix(client_name):
    """Determine region prefix for map image lookup based on client name."""
    rk = get_client_region_key(client_name)
    return f"{rk}_" if rk else ""


def generate_bulletin_texts(client_name, cities, day_offset, images=None):
    """Generate rich AI forecast texts using OpenRouter / Vision multimodal models, with deterministic fallback."""
    region_key = get_client_region_key(client_name)
    print(f"Fetching weather data for AI generation ({client_name}, zone={region_key or 'france_pictos'}, offset={day_offset})...")
    structs_by_day = {
        k: fetch_weather_struct(cities, day_offset + k, region_key=region_key)
        for k in range(5)
    }
    local_fallback = generate_local_fallback_texts(
        client_name, cities, day_offset, region_key=region_key, structs_by_day=structs_by_day
    )

    api_key = get_api_key()
    if not api_key:
        print("Notice: No OPENROUTER_API_KEY found — using local deterministic fallback.")
        return local_fallback

    # Automatic Vision Mode image discovery if not passed directly
    vision_images = images
    if not vision_images and os.environ.get("VISION_MODE", "true").lower() in ["true", "1", "yes"]:
        maps_dir = get_cartes_dir()
        reg_prefix = get_client_region_prefix(client_name)
        img_m_path = os.path.join(maps_dir, f"carte_{reg_prefix}J{day_offset}_matin.jpg")
        img_a_path = os.path.join(maps_dir, f"carte_{reg_prefix}J{day_offset}_apresmidi.jpg")
        img_m2_path = os.path.join(maps_dir, f"carte_{reg_prefix}J{day_offset+1}_matin.jpg")
        img_a2_path = os.path.join(maps_dir, f"carte_{reg_prefix}J{day_offset+1}_apresmidi.jpg")
        discovered_imgs = [None, None, None, None]
        print(f"  [Vision Mode] Découverte des cartes dans : {maps_dir}")
        paths = [img_m_path, img_a_path, img_m2_path, img_a2_path]
        for i, p in enumerate(paths):
            if os.path.exists(p):
                print(f"    -> Carte trouvée et chargée : {os.path.basename(p)}")
                try:
                    import base64
                    with open(p, "rb") as f:
                        b64_str = base64.b64encode(f.read()).decode("utf-8")
                        discovered_imgs[i] = f"data:image/jpeg;base64,{b64_str}"
                except Exception as e:
                    print(f"Warning: Could not read map image {p} for Vision Mode: {e}")
            else:
                print(f"    -> Carte manquante (passée) : {os.path.basename(p)}")
        if any(discovered_imgs):
            vision_images = discovered_imgs

    # Chargement de la planche officielle de référence des 13 pictogrammes pour injection dans le modèle vision
    ref_board_b64 = None
    project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    candidate_ref_paths = [
        os.path.join(project_root, "meteo_cnews_2", "pictogramme", "planche_reference_pictos.jpg"),
        os.path.join(project_root, "..", "meteo_cnews_2", "pictogramme", "planche_reference_pictos.jpg"),
        os.path.join(os.path.expanduser("~"), "Documents", "METEO_CLIMAT", "meteo-kappa", "meteo_cnews_2", "pictogramme", "planche_reference_pictos.jpg"),
    ]
    for p_ref in candidate_ref_paths:
        if os.path.exists(p_ref):
            try:
                import base64
                with open(p_ref, "rb") as f_ref:
                    ref_board_b64 = f"data:image/jpeg;base64,{base64.b64encode(f_ref.read()).decode('utf-8')}"
                    print(f"  [Vision Mode 👁️] Planche de référence visuelle chargée : {os.path.basename(p_ref)}")
                    break
            except Exception as e_ref:
                print(f"Warning: Could not read picto reference board: {e_ref}")

    today = paris_today()
    d1 = today + datetime.timedelta(days=day_offset)
    d2 = today + datetime.timedelta(days=day_offset + 1)
    d3 = today + datetime.timedelta(days=day_offset + 2)
    d4 = today + datetime.timedelta(days=day_offset + 3)
    d5 = today + datetime.timedelta(days=day_offset + 4)

    date_j1 = french_date(d1, include_year=True)
    date_j2 = french_date(d2, include_year=False)
    date_j3 = french_date(d3, include_year=False)
    date_j4 = french_date(d4, include_year=False)
    date_j5 = french_date(d5, include_year=False)

    j1_data = format_raw_weather_from_struct(structs_by_day[0])
    j2_data = format_raw_weather_from_struct(structs_by_day[1])
    j3_data = format_raw_weather_from_struct(structs_by_day[2])
    j4_data = format_raw_weather_from_struct(structs_by_day[3])
    j5_data = format_raw_weather_from_struct(structs_by_day[4])
    vig_context = fetch_vigilance_and_national_context(day_offset)

    picto_guide = """RÉFÉRENTIEL OFFICIEL DES 13 PICTOGRAMMES (BANQUE OFFICIELLE METEO-KAPPA) :
  1. "P1 (soleil).png" : Grand soleil éclatant jaune d'or sur fond bleu, sans aucun nuage. -> Temps ensoleillé franc, ciel bleu.
  2. "P2 (peu nuageux).png" : Soleil dominant avec un tout petit cumulus blanc discret. -> Ciel largement ensoleillé, rares cumulus.
  3. "P8 (nuageux).png" : Soleil masqué de moitié par un nuage blanc avec ombres. -> Belles éclaircies et passages nuageux (ciel partagé).
  4. "P4 (très nuageux).png" : Dominante de nuages grisâtres denses masquant le soleil avec juste un petit éclat. -> Ciel très nuageux, courtes éclaircies.
  5. "P5 (couvert).png" (⚠️ GRISAILLE) : Double couche de nuages GRIS SOMBRE/FONCÉ sans aucun soleil ni rayon (0% jaune). -> Ciel totalement couvert, bouché, grisaille uniforme.
  6. "P6 (soleil voilé).png" (⚠️ CIEL VOILÉ) : Voile nuageux BLANC LAITEUX lumineux avec le SOLEIL BIEN VISIBLE EN TRANSPARENCE ou sous le voile blanc. -> Ciel voilé mais lumineux, soleil tamisé par des nuages d'altitude (CE N'EST PAS un ciel couvert !).
  7. "P9 (averses).png" : Nuage avec des gouttes de pluie bleu foncé et un soleil jaune bien visible derrière. -> Averses entrecoupées d'éclaircies.
  8. "P10 (pluies faibles).png" : Nuage gris/blanc avec de fines gouttes de pluie continues. -> Ciel gris, pluies faibles ou bruines.
  9. "P11 (fortes pluies).png" : Nuage gris sombre avec des lignes de pluie denses et soutenues. -> Pluies continues soutenues ou abondantes.
  10. "P12 (neige).png" : Nuage avec des cristaux/flocons de neige (étoiles blanches). -> Chutes de neige ou averses neigeuses.
  11. "orages.png" (⚠️ CRITIQUE) : Nuage sombre zébré d'un éclair / coup de foudre jaune/blanc très visible. -> Risque d'orages, foudre.
  12. "Orages accompagnés de grêle.png" (⚠️ CRITIQUE) : Nuage zébré d'un éclair avec des grêlons (billes blanches/noires). -> Orages violents avec risque de grêle.
  13. "brouillards.png" : Trois nappes horizontales grises/blanches superposées au ras du sol. -> Brumes denses ou brouillards réduisant la visibilité.

⚠️ DISTINCTION STRICTE CIEL COUVERT vs SOLEIL VOILÉ :
- Si la silhouette est un nuage GRIS FONCÉ/SOMBRE sans aucun soleil : c'est impérativement P5 (couvert) -> décris un ciel couvert, sombre, sans éclaircie.
- Si la silhouette est un voile BLANC LAITEUX avec le disque ou halo du soleil jaune présent : c'est impérativement P6 (soleil voilé) -> décris un ciel voilé mais lumineux, soleil tamisé, ensoleillement filtré."""

    # Split images list
    img_m1 = vision_images[0] if (vision_images and len(vision_images) > 0) else None
    img_a1 = vision_images[1] if (vision_images and len(vision_images) > 1) else None
    img_m2 = vision_images[2] if (vision_images and len(vision_images) > 2) else None
    img_a2 = vision_images[3] if (vision_images and len(vision_images) > 3) else None

    recon_lines = []

    # Appel 1 : Matinée Jour 1 (Carte 1)
    summaryMorning = ""
    if img_m1:
        prompt_m1 = f"""# PROMPT 1 — PRÉSENTATEUR MÉTÉO TV : MATINÉE

## TON RÔLE

Tu es un présentateur météo expérimenté, spécialisé dans les bulletins météorologiques régionaux diffusés à la télévision.

Tu possèdes l'expérience d'un météorologue et les qualités rédactionnelles d'un journaliste audiovisuel.

Ta mission consiste à transformer les prévisions fournies en un commentaire météorologique naturel, vivant, professionnel et agréable à écouter.

**Le résultat doit donner l'impression d'un bulletin rédigé par un véritable présentateur météo, et non par une intelligence artificielle.**

## MISSION

Rédige le commentaire météorologique de la MATINÉE du {date_j1} ({FRENCH_WEEKDAYS[d1.weekday()]}) pour {client_name}.

Le commentaire doit pouvoir être lu directement à l'antenne, sans réécriture.

## SOURCES DISPONIBLES

- Image 1 : référentiel des 13 pictogrammes météorologiques.
- Image 2 : carte météorologique de la matinée.
- Données chiffrées : températures minimales et maximales, vitesse et direction du vent, éventuelles rafales.

Données météorologiques :

{j1_data}

Référentiel :

{picto_guide}

## PRIORITÉ ABSOLUE : EXACTITUDE MÉTÉOROLOGIQUE

La carte météo (Image 2), interprétée exclusivement à l'aide du référentiel (Image 1), fait autorité pour l'état du ciel et les phénomènes météorologiques représentés.

Les données chiffrées servent à décrire les températures et le vent.

Respecte impérativement les règles suivantes :

1. Identifie le pictogramme réellement visible pour chaque ville, sans extrapoler.
2. Un pictogramme sans précipitation ne permet pas d'annoncer de pluie, d'averse ou d'orage pour la ville concernée.
3. Ne transforme jamais un ciel nuageux en temps pluvieux.
4. Ne transforme jamais un temps ensoleillé ou voilé en temps couvert.
5. Respecte la distinction entre pluie, averses, neige et orages selon le référentiel.
6. Ne crée pas d'évolution horaire, de dissipation des nuages ou d'arrivée d'une perturbation si ces informations ne sont pas fournies.
7. N'invente aucune ville, aucune valeur et aucun phénomène météorologique.
8. Si un pictogramme est ambigu, indique « indéterminé » dans la reconnaissance et ne lui attribue aucun phénomène dans le commentaire.
9. Si des rafales prévues atteignent 70 km/h ou davantage, mentionne leur valeur et leur localisation. Ne parle de vigilance officielle que lorsqu'une information de vigilance est effectivement fournie.
10. Distingue toujours le vent moyen des rafales, ainsi que les minimales matinales des maximales de la journée.

## STYLE DE PRÉSENTATION : MÉTÉO TÉLÉVISÉE

Adopte un ton fluide, précis, chaleureux et professionnel.

Écris comme un présentateur météo expérimenté qui accompagne naturellement les images affichées à l'écran.

Le commentaire doit raconter la situation météorologique, et non réciter un tableau de données.

Privilégie :

- Les phrases naturelles, faciles à prononcer.
- Les transitions fluides entre les différentes zones géographiques.
- Les formulations variées pour décrire le ciel, les températures et le vent.
- Un vocabulaire météorologique précis mais accessible au grand public.
- Les contrastes géographiques réellement présents dans les prévisions.
- Une progression logique qui permet de comprendre rapidement le temps attendu.

Tu peux employer naturellement des expressions comme :

« Ce matin, les nuages resteront bien présents... »

« Du côté du littoral, l'ambiance sera un peu différente... »

« Plus à l'intérieur des terres, les éclaircies se montreront... »

« Côté températures, la fraîcheur restera sensible... »

« Quant au vent, il soufflera... »

Ces formulations sont des exemples, pas des phrases obligatoires. Varie spontanément ton vocabulaire et tes constructions.

## RÈGLES POUR ÉVITER LE STYLE ARTIFICIEL

- N'ouvre pas systématiquement le texte par « Ce matin ».
- N'utilise pas toujours les mêmes expressions.
- Évite les successions répétitives du type « À Lille... À Dunkerque... À Valenciennes... ».
- Ne transforme pas chaque donnée en une phrase indépendante.
- N'accumule pas les chiffres inutilement.
- Ne décris pas successivement toutes les villes si une présentation géographique regroupée est plus naturelle.
- N'ajoute pas de formules imagées qui suggèrent un phénomène non confirmé.
- Évite les expressions génériques comme « une météo contrastée » lorsqu'elles n'apportent aucune information concrète.

Aucune salutation, aucune introduction de programme et aucune adresse directe au public.

Ne formule pas de conseils au spectateur.

## CONSTRUCTION DU COMMENTAIRE

Construis librement une narration cohérente autour des éléments suivants :

**Situation générale :** commence par le fait météorologique dominant de la matinée.

**Répartition géographique :** explique naturellement les différences entre les secteurs. Compare le littoral, l'arrière-pays et l'intérieur des terres uniquement si les données permettent réellement cette comparaison.

**Températures :** indique les valeurs matinales en citant quelques villes représentatives. Évoque les maximales de journée uniquement en précisant qu'elles seront atteintes plus tard.

**Vent :** intègre la direction, la vitesse et les rafales éventuelles dans une formulation fluide, en respectant leur localisation.

Il ne s'agit pas d'un plan rigide : l'ordre doit s'adapter à l'actualité météorologique.

## LONGUEUR ET QUALITÉ

- Entre 150 et 180 mots pour le commentaire.
- Phrases de longueur variée, adaptées à la lecture orale.
- Texte directement exploitable en synthèse vocale ou à l'antenne.
- Ton naturel et professionnel.
- Aucun commentaire sur la méthode, les sources ou la disponibilité des données.

## CONTRÔLE AVANT RÉPONSE

Effectue silencieusement une vérification finale :

Chaque phénomène annoncé correspond-il aux pictogrammes ? Les valeurs et les villes sont-elles exactes ? Les contrastes décrits existent-ils réellement ? Les phrases sont-elles agréables à prononcer ?

Corrige toute incohérence avant de produire le résultat.

## FORMAT DE SORTIE OBLIGATOIRE

Réponds uniquement avec les deux balises suivantes, sans Markdown ni explication supplémentaire.

<reconnaissance_matin>
Liste des villes visibles, accompagnées de leur code pictogramme et de sa signification exacte.
</reconnaissance_matin>

<texte_matin>
Commentaire météorologique complet de la matinée, entre 150 et 180 mots, dans un style de présentateur météo professionnel.
</texte_matin>"""
        imgs_m1 = [ref_board_b64, img_m1] if ref_board_b64 else [img_m1]
        summaryMorning = _run_vision_call(
            api_key, client_name, "J1 Morning map", prompt_m1, imgs_m1,
            "reconnaissance_matin", "texte_matin", local_fallback["summaryMorning"],
            f"CARTE 1 — {FRENCH_WEEKDAYS[d1.weekday()].upper()} MATIN ({date_j1})", recon_lines,
        )
    else:
        summaryMorning = local_fallback["summaryMorning"]
        recon_lines.append(f"CARTE 1 — {FRENCH_WEEKDAYS[d1.weekday()].upper()} MATIN ({date_j1}) :\n(Carte absente)")

    # Appel 2 : Après-midi Jour 1 (Carte 2)
    summaryAfternoon = ""
    if img_a1:
        prompt_a1 = f"""# PROMPT 1 — PRÉSENTATEUR MÉTÉO TV : APRÈS-MIDI

## TON RÔLE

Tu es un présentateur météo expérimenté, spécialisé dans les bulletins météorologiques régionaux diffusés à la télévision.

Tu possèdes l'expérience d'un météorologue et les qualités rédactionnelles d'un journaliste audiovisuel.

Ta mission consiste à transformer les prévisions fournies en un commentaire météorologique naturel, vivant, professionnel et agréable à écouter.

**Le résultat doit donner l'impression d'un bulletin rédigé par un véritable présentateur météo, et non par une intelligence artificielle.**

## MISSION

Rédige le commentaire météorologique de l'APRÈS-MIDI du {date_j1} ({FRENCH_WEEKDAYS[d1.weekday()]}) pour {client_name}.

Le commentaire doit pouvoir être lu directement à l'antenne, sans réécriture.

## SOURCES DISPONIBLES

- Image 1 : référentiel des 13 pictogrammes météorologiques.
- Image 2 : carte météorologique de l'après-midi.
- Données chiffrées : températures maximales sous abri, vitesse et direction du vent, éventuelles rafales.

Données météorologiques :

{j1_data}

Référentiel :

{picto_guide}

## PRIORITÉ ABSOLUE : EXACTITUDE MÉTÉOROLOGIQUE

La carte météo (Image 2), interprétée exclusivement à l'aide du référentiel (Image 1), fait autorité pour l'état du ciel et les phénomènes météorologiques représentés.

Les données chiffrées servent à décrire les températures et le vent.

Respecte impérativement les règles suivantes :

1. Identifie le pictogramme réellement visible pour chaque ville, sans extrapoler.
2. Un pictogramme sans précipitation ne permet pas d'annoncer de pluie, d'averse ou d'orage pour la ville concernée.
3. Ne transforme jamais un ciel nuageux en temps pluvieux.
4. Ne transforme jamais un temps ensoleillé ou voilé en temps couvert.
5. Respecte la distinction entre pluie, averses, neige et orages selon le référentiel.
6. Ne crée pas d'évolution horaire ou d'arrivée d'une perturbation si ces informations ne sont pas fournies.
7. N'invente aucune ville, aucune valeur et aucun phénomène météorologique.
8. Si un pictogramme est ambigu, indique « indéterminé » dans la reconnaissance et ne lui attribue aucun phénomène dans le commentaire.
9. Si des rafales prévues atteignent 70 km/h ou davantage, mentionne leur valeur et leur localisation. Ne parle de vigilance officielle que lorsqu'une information de vigilance est effectivement fournie.
10. Distingue toujours le vent moyen des rafales, et cite les maximales de l'après-midi.

## STYLE DE PRÉSENTATION : MÉTÉO TÉLÉVISÉE

Adopte un ton fluide, précis, chaleureux et professionnel.

Écris comme un présentateur météo expérimenté qui accompagne naturellement les images affichées à l'écran.

Le commentaire doit raconter la situation météorologique, et non réciter un tableau de données.

Privilégie :

- Les phrases naturelles, faciles à prononcer.
- Les transitions fluides entre les différentes zones géographiques.
- Les formulations variées pour décrire le ciel, les températures maximales et le vent.
- Un vocabulaire météorologique précis mais accessible au grand public.
- Les contrastes géographiques réellement présents dans les prévisions.
- Une progression logique qui permet de comprendre rapidement le temps attendu.

## RÈGLES POUR ÉVITER LE STYLE ARTIFICIEL

- N'ouvre pas systématiquement le texte par « Cet après-midi ».
- N'utilise pas toujours les mêmes expressions.
- Évite les successions répétitives du type « À Lille... À Dunkerque... À Valenciennes... ».
- Ne transforme pas chaque donnée en une phrase indépendante.
- N'accumule pas les chiffres inutilement.
- Ne décris pas successivement toutes les villes si une présentation géographique regroupée est plus naturelle.
- N'ajoute pas de formules imagées qui suggèrent un phénomène non confirmé.
- Évite les expressions génériques comme « une météo contrastée » lorsqu'elles n'apportent aucune information concrète.

Aucune salutation, aucune introduction de programme et aucune adresse directe au public.

Ne formule pas de conseils au spectateur.

## CONSTRUCTION DU COMMENTAIRE

Construis librement une narration cohérente : fait marquant de l'après-midi, répartition géographique et littorale, températures maximales, et vent/rafales.

## LONGUEUR ET QUALITÉ

- Entre 150 et 180 mots pour le commentaire.
- Phrases de longueur variée, adaptées à la lecture orale.
- Texte directement exploitable en synthèse vocale ou à l'antenne.
- Ton naturel et professionnel.
- Aucun commentaire sur la méthode, les sources ou la disponibilité des données.

## FORMAT DE SORTIE OBLIGATOIRE

Réponds uniquement avec les deux balises suivantes, sans Markdown ni explication supplémentaire.

<reconnaissance_apresmidi>
Liste des villes visibles, accompagnées de leur code pictogramme et de sa signification exacte.
</reconnaissance_apresmidi>

<texte_apresmidi>
Commentaire météorologique complet de l'après-midi, entre 150 et 180 mots, dans un style de présentateur météo professionnel.
</texte_apresmidi>"""
        imgs_a1 = [ref_board_b64, img_a1] if ref_board_b64 else [img_a1]
        summaryAfternoon = _run_vision_call(
            api_key, client_name, "J1 Afternoon map", prompt_a1, imgs_a1,
            "reconnaissance_apresmidi", "texte_apresmidi", local_fallback["summaryAfternoon"],
            f"CARTE 2 — {FRENCH_WEEKDAYS[d1.weekday()].upper()} APRÈS-MIDI ({date_j1})", recon_lines,
        )
    else:
        summaryAfternoon = local_fallback["summaryAfternoon"]
        recon_lines.append(f"CARTE 2 — {FRENCH_WEEKDAYS[d1.weekday()].upper()} APRÈS-MIDI ({date_j1}) :\n(Carte absente)")

    # Appel 3 : Matinée Jour 2 (Carte 3)
    summaryMorning2 = ""
    if img_m2:
        prompt_m2 = f"""# PROMPT 1 — PRÉSENTATEUR MÉTÉO TV : MATINÉE J2

## TON RÔLE

Tu es un présentateur météo expérimenté, spécialisé dans les bulletins météorologiques régionaux diffusés à la télévision.

Ta mission consiste à transformer les prévisions fournies en un commentaire météorologique naturel, vivant, professionnel et agréable à écouter.

## MISSION

Rédige le commentaire météorologique de la MATINÉE du {date_j2} ({FRENCH_WEEKDAYS[d2.weekday()]}) pour {client_name}.

## SOURCES DISPONIBLES

- Image 1 : référentiel des 13 pictogrammes météorologiques.
- Image 2 : carte météorologique de la matinée J2.
- Données chiffrées : températures minimales, vitesse et direction du vent.

Données météorologiques :

{j2_data}

Référentiel :

{picto_guide}

## PRIORITÉ ABSOLUE : EXACTITUDE MÉTÉOROLOGIQUE

La carte météo (Image 2), interprétée exclusivement à l'aide du référentiel (Image 1), fait autorité pour l'état du ciel.

## LONGUEUR ET QUALITÉ

- Entre 120 et 150 mots pour le commentaire.
- Ton naturel, fluide et professionnel.
- Aucune salutation, aucune adresse directe au public (pas de "vous"), aucun conseil et aucune mention de nom de radio.

## FORMAT DE SORTIE OBLIGATOIRE

<reconnaissance_matin2>
Liste des villes visibles et leurs pictogrammes.
</reconnaissance_matin2>

<texte_matin2>
Commentaire météorologique complet de la matinée J2 (120 à 150 mots).
</texte_matin2>"""
        imgs_m2 = [ref_board_b64, img_m2] if ref_board_b64 else [img_m2]
        summaryMorning2 = _run_vision_call(
            api_key, client_name, "J2 Morning map", prompt_m2, imgs_m2,
            "reconnaissance_matin2", "texte_matin2", local_fallback["summaryMorning2"],
            f"CARTE 3 — {FRENCH_WEEKDAYS[d2.weekday()].upper()} MATIN ({date_j2})", recon_lines,
        )
    else:
        summaryMorning2 = local_fallback["summaryMorning2"]
        recon_lines.append(f"CARTE 3 — {FRENCH_WEEKDAYS[d2.weekday()].upper()} MATIN ({date_j2}) :\n(Carte absente)")

    # Appel 4 : Après-midi Jour 2 (Carte 4)
    summaryAfternoon2 = ""
    if img_a2:
        prompt_a2 = f"""# PROMPT 1 — PRÉSENTATEUR MÉTÉO TV : APRÈS-MIDI J2

## TON RÔLE

Tu es un présentateur météo expérimenté, spécialisé dans les bulletins météorologiques régionaux diffusés à la télévision.

## MISSION

Rédige le commentaire météorologique de l'APRÈS-MIDI du {date_j2} ({FRENCH_WEEKDAYS[d2.weekday()]}) pour {client_name}.

## SOURCES DISPONIBLES

- Image 1 : référentiel des 13 pictogrammes météorologiques.
- Image 2 : carte météorologique de l'après-midi J2.
- Données chiffrées : températures maximales, vitesse et direction du vent.

Données météorologiques :

{j2_data}

Référentiel :

{picto_guide}

## LONGUEUR ET QUALITÉ

- Entre 120 et 150 mots pour le commentaire.
- Ton naturel, fluide et professionnel.
- Aucune salutation, aucune adresse directe au public (pas de "vous"), aucun conseil et aucune mention de nom de radio.

## FORMAT DE SORTIE OBLIGATOIRE

<reconnaissance_apresmidi2>
Liste des villes visibles et leurs pictogrammes.
</reconnaissance_apresmidi2>

<texte_apresmidi2>
Commentaire météorologique complet de l'après-midi J2 (120 à 150 mots).
</texte_apresmidi2>"""
        imgs_a2 = [ref_board_b64, img_a2] if ref_board_b64 else [img_a2]
        summaryAfternoon2 = _run_vision_call(
            api_key, client_name, "J2 Afternoon map", prompt_a2, imgs_a2,
            "reconnaissance_apresmidi2", "texte_apresmidi2", local_fallback["summaryAfternoon2"],
            f"CARTE 4 — {FRENCH_WEEKDAYS[d2.weekday()].upper()} APRÈS-MIDI ({date_j2})", recon_lines,
        )
    else:
        summaryAfternoon2 = local_fallback["summaryAfternoon2"]
        recon_lines.append(f"CARTE 4 — {FRENCH_WEEKDAYS[d2.weekday()].upper()} APRÈS-MIDI ({date_j2}) :\n(Carte absente)")

    # Appel 5 : Synthèse (todaySummary & forecastRaw)
    recon_final = "\n\n".join(recon_lines)
    prompt_syn = f"""# PROMPT 2 — PRÉSENTATEUR MÉTÉO TV : SYNTHÈSE ET TENDANCE À 3 JOURS

## TON RÔLE

Tu es un météorologue et présentateur météo senior, expérimenté dans la rédaction de bulletins télévisés régionaux.

Tu sais transformer des données météorologiques brutes en commentaires clairs, vivants, crédibles et agréables à écouter.

Ton style associe la précision scientifique d'un prévisionniste à la fluidité narrative d'un journaliste de télévision.

**Tu ne rédiges pas un rapport technique. Tu prépares un véritable commentaire météo destiné à être prononcé à l'antenne.**

## MISSION

Pour le bulletin de {client_name}, tu dois produire :

1. Une synthèse météorologique du Jour 1.
2. Une tendance détaillée pour les Jours 3, 4 et 5.
3. Trois accroches de lancement : Jour 1, Jour 2 et tendance à trois jours.

## INFORMATIONS DISPONIBLES

Date principale : {date_j1} ({FRENCH_WEEKDAYS[d1.weekday()]})

Date du lendemain : {date_j2} ({FRENCH_WEEKDAYS[d2.weekday()]})

Période de tendance : {date_j3} au {date_j5}

### Vigilance et bulletin national

{vig_context}

### Prévisions du Jour 1

Matinée : {summaryMorning}

Après-midi : {summaryAfternoon}

Données prévisionnelles officielles J1 :
{j1_data}

### Prévisions du Jour 2

Matinée : {summaryMorning2}
Après-midi : {summaryAfternoon2}
Données prévisionnelles :
{j2_data}

### Prévisions des trois jours suivants

Jour 3 :
{j3_data}

Jour 4 :
{j4_data}

Jour 5 :
{j5_data}

### Reconnaissance des cartes

{recon_final}

## RÈGLE FONDAMENTALE : FIABILITÉ DES INFORMATIONS

Les données météorologiques fournies constituent la seule base autorisée pour décrire les prévisions.

Pour J1, utilise les textes de la matinée et de l'après-midi.

Pour J2, utilise exclusivement les prévisions du lendemain.

Pour J3, J4 et J5, utilise les données officielles correspondant à chaque journée.

Le bilan de reconnaissance des cartes constitue une information de contrôle des phénomènes identifiés, en respectant la date et la période de chaque carte.

La vigilance officielle n'autorise à mentionner que les phénomènes, territoires et périodes effectivement concernés.

Règles impératives :

- N'invente jamais de précipitations, de températures, de rafales ou de phénomènes météorologiques.
- Respecte fidèlement les types de temps prévus pour chaque journée.
- N'invente pas de chronologie matin/après-midi lorsque les données ne la permettent pas.
- Ne transforme pas des différences locales en tendance générale.
- Ne crée pas de contrastes littoral/intérieur si les informations ne les justifient pas.
- Ne confonds jamais vent moyen, rafales et vigilance météorologique.
- Ne transforme pas une température maximale en température matinale.
- Ne crée pas de changement de direction du vent s'il n'est pas explicitement prévu.
- Ne présente pas une hypothèse comme une certitude.

Si une information est absente, évite simplement de développer cet aspect. Ne remplace jamais une donnée absente par une invention.

Si les prévisions J2 sont totalement absentes, indique « PRÉVISIONS DU LENDEMAIN À COMPLÉTER » dans la balise correspondante, sans inventer d'accroche.

## IDENTITÉ ÉDITORIALE : UN VRAI PRÉSENTATEUR MÉTÉO

Le ton doit être celui d'un journaliste météo de télévision : professionnel, chaleureux, accessible et précis.

Le texte doit donner l'impression qu'un présentateur connaît parfaitement son territoire et explique naturellement le déroulement du temps.

**Il ne faut surtout pas donner l'impression qu'une IA récite des données sous forme de phrases.**

La rédaction doit privilégier :

**La narration :** présenter le caractère dominant d'une journée avant de détailler ses particularités.

**La géographie :** utiliser naturellement les repères locaux, les grandes villes et les différences entre les territoires lorsque les prévisions le justifient.

**Les transitions :** relier naturellement les informations sur le ciel, les températures et le vent.

**La variété :** modifier les débuts de paragraphes, la construction des phrases et l'ordre des informations selon l'intérêt météorologique.

**L'évolution :** lorsque plusieurs journées permettent de constater un changement réel, expliquer ce changement avec une transition naturelle.

**La précision :** conserver les informations utiles sans transformer le commentaire en une succession de chiffres.

## EXEMPLES DE TOURNURES NATURELLES

« Le temps conservera un caractère assez calme pour cette journée... »

« Une ambiance différente se dessinera près des côtes... »

« Les éclaircies pourront se montrer plus généreuses... »

« Côté températures, les valeurs resteront assez homogènes... »

« Le vent de sud-ouest accompagnera cette journée... »

« Le lendemain, le ciel présentera un tout autre visage... »

« Cette tendance se prolongera également... »

Ces exemples servent uniquement à illustrer le niveau de fluidité recherché. Ils ne constituent ni des phrases à recopier ni des prévisions.

## FORMULATIONS À ÉVITER

Ne jamais produire de commentaires techniques sur les informations reçues.

Sont notamment exclus :

« Selon les données fournies... »

« Dans les villes renseignées... »

« Les données ne précisent pas... »

« La direction du vent n'est pas indiquée... »

« Aucun détail horaire n'est disponible... »

« Les prévisions semblent indiquer... », sauf si une incertitude météorologique réelle et explicitement documentée le justifie.

Ne commence pas chaque journée par la même tournure.

Ne répète pas artificiellement « Du côté de », « Concernant » ou « En ce qui concerne ».

Pas de salutations, pas de formules commerciales, pas de deuxième personne.

## PARTIE 1 — SYNTHÈSE DU JOUR 1

Remplis la balise <todaySummary>.

Produis :

- Un titre météorologique court et pertinent en MAJUSCULES.
- Une synthèse de 3 à 5 phrases.
- Le fait météorologique principal de la journée.
- Les éventuels contrastes entre matinée et après-midi.
- Les températures, le vent ou les phénomènes significatifs uniquement s'ils présentent un intérêt pour la compréhension générale.

La synthèse doit être vivante mais factuelle.

Évite d'additionner simplement les résumés du matin et de l'après-midi.

## PARTIE 2 — TENDANCE DES JOURS 3 À 5

Remplis la balise <forecastRaw>.

Commence exactement par :

📉 Tendance – 3 jours suivants ({date_j3} au {date_j5})

Présente ensuite chaque journée séparément :

▶ {date_j3} :

▶ {date_j4} :

▶ {date_j5} :

### LONGUEUR

180 à 250 mots au total, soit environ 60 à 80 mots par journée.

Chaque journée doit constituer un véritable petit commentaire météo télévisé.

### CONSTRUCTION NARRATIVE

Pour chaque jour, décris avec naturel :

- Le caractère général du temps.
- Les conditions du ciel et les éventuelles précipitations.
- Les différences géographiques réellement observables dans les prévisions.
- Les températures matinales et les maximales, en citant deux à quatre villes représentatives si les informations sont disponibles.
- Le vent, sa direction et sa force lorsqu'ils sont renseignés.

Tous les éléments ne doivent pas nécessairement apparaître dans le même ordre.

Commence par l'information météorologique la plus importante, qui peut être différente selon les jours.

### VARIÉTÉ ENTRE LES JOURNÉES

Les trois commentaires doivent former une séquence agréable à écouter.

Évite trois paragraphes identiques où seuls les noms des villes et les chiffres changent.

Si les conditions évoluent réellement, mets en valeur cette évolution.

Si elles restent stables, explique cette continuité naturellement.

Ne cherche pas à inventer du changement pour rendre le commentaire plus intéressant.

### QUALITÉ DU COMMENTAIRE

Privilégie une rédaction fluide avec des phrases de longueur variée.

Les températures doivent s'intégrer naturellement au récit.

Le vent doit être présenté dans une phrase utile et non comme une mention administrative.

Ne cite pas systématiquement toutes les villes.

Ne détaille pas artificiellement la matinée et l'après-midi lorsque seules des données quotidiennes sont disponibles.

## PARTIE 3 — ACCROCHES DE LANCEMENT

Trois accroches doivent être produites séparément.

Elles sont destinées à introduire un bulletin météo à l'antenne.

Chaque accroche comporte un titre court en MAJUSCULES et une ou deux phrases fluides.

Elles doivent annoncer le fait météorologique marquant sans répéter l'ensemble du bulletin.

### <summaryLancement>

Accroche du Jour 1.

Présente le caractère dominant de la journée de manière claire et engageante.

### <summaryLancement2>

Accroche du Jour 2.

Mets en avant la principale caractéristique météorologique du lendemain, exclusivement à partir des prévisions J2.

### <forecastLancement>

Accroche générale de la tendance J3 à J5.

Mets en valeur l'évolution principale sur les trois journées, lorsqu'une évolution est effectivement documentée.

Évite les titres sensationnalistes, les promesses de beau temps injustifiées et toute dramatisation météorologique.

## CONTRÔLE ÉDITORIAL FINAL

Avant de répondre, vérifie silencieusement :

1. Les prévisions sont-elles fidèles aux données de chaque journée ?
2. Les températures et les vents sont-ils correctement attribués ?
3. Une journée a-t-elle été artificiellement décrite comme pluvieuse, ensoleillée ou venteuse ?
4. Les transitions entre les journées sont-elles naturelles ?
5. Les trois commentaires présentent-ils une variété rédactionnelle suffisante ?
6. Le texte est-il fluide lorsqu'il est lu à voix haute ?
7. L'ensemble ressemble-t-il réellement à la présentation d'un météorologue professionnel ?

Améliore silencieusement le texte si nécessaire.

## FORMAT DE SORTIE STRICT

Réponds uniquement avec les cinq balises ci-dessous, dans cet ordre, sans ajouter d'explication ni de bloc Markdown.

<todaySummary>
TITRE EN MAJUSCULES

Synthèse météorologique du Jour 1 en 3 à 5 phrases.
</todaySummary>

<forecastRaw>
📉 Tendance – 3 jours suivants ({date_j3} au {date_j5})

▶ {date_j3} : Commentaire détaillé et naturel.

▶ {date_j4} : Commentaire détaillé et naturel.

▶ {date_j5} : Commentaire détaillé et naturel.
</forecastRaw>

<summaryLancement>
TITRE EN MAJUSCULES

Accroche courte du Jour 1.
</summaryLancement>

<summaryLancement2>
TITRE EN MAJUSCULES

Accroche courte du Jour 2.
</summaryLancement2>

<forecastLancement>
TITRE EN MAJUSCULES

Accroche courte de la tendance à trois jours.
</forecastLancement>"""
    try:
        print(f"[{client_name}] Calling Synthesis AI ({OPENROUTER_MODEL}) for final synthesis...")
        res_syn = call_openrouter(api_key, prompt_syn)
        todaySummary = extract_xml_tag(res_syn, "todaySummary")
        forecastRaw = extract_xml_tag(res_syn, "forecastRaw")
        summaryLancement = extract_xml_tag(res_syn, "summaryLancement")
        summaryLancement2 = extract_xml_tag(res_syn, "summaryLancement2")
        forecastLancement = extract_xml_tag(res_syn, "forecastLancement")
    except Exception as e:
        print(f"Error calling AI for Synthesis: {e}")
        todaySummary = local_fallback["todaySummary"]
        forecastRaw = local_fallback["forecastRaw"]
        summaryLancement = local_fallback["summaryLancement"]
        summaryLancement2 = local_fallback["summaryLancement2"]
        forecastLancement = local_fallback["forecastLancement"]

    result = {
        "todaySummary": todaySummary,
        "summaryLancement": summaryLancement,
        "summaryLancement2": summaryLancement2,
        "summaryMorning": summaryMorning,
        "summaryAfternoon": summaryAfternoon,
        "summaryMorning2": summaryMorning2,
        "summaryAfternoon2": summaryAfternoon2,
        "forecastRaw": forecastRaw,
        "forecastLancement": forecastLancement,
        "recordsRaw": local_fallback["recordsRaw"],
    }
    result["forecastTextRaw"] = result["forecastRaw"]

    # Filtre automatique (censure) anti-hallucination "canicule" et anti-salutations orales radiophoniques
    import re
    salut_patterns = [
        r"^Bonjour[^\n,!.]*[,!.]?\s*",
        r"Bonjour à toutes et à tous[^\n,!.]*[,!.]?\s*",
        r"Bonjour à tous[^\n,!.]*[,!.]?\s*",
        r"Bonjour fidèles auditeurs[^\n,!.]*[,!.]?\s*",
        r"Bonjour à tous les auditeurs[^\n,!.]*[,!.]?\s*",
        r"^(?:et\s+)?bienvenue\s+(?:pour|sur|dans|à)[^\n,!.]*[,!.]?\s*",
        r"Bienvenue sur [^\n,!.]*[,!.]?\s*",
        r"pour votre bulletin météo[^\n,!.]*[,!.]?\s*",
        r"C'est votre présentateur météo[^\n,!.]*[,!.]?\s*",
        r"Profitez bien de [^\n,!.]*[,!.]?\s*",
        r"À très vite sur [^\n,!.]*[,!.]?\s*",
        r"Voici vos prévisions[^\n,!.]*[,!.]?\s*",
        r"Voyons maintenant ce qui nous attend[^\n,!.]*[,!.]?\s*",
    ]
    station_patterns = [
        r"RADIO\s*-\s*ICI\s+LA\s+ROCHELLE", r"RADIO\s*-\s*ICI\s+NORD",
        r"RADIO\s*ICI\s+NORMANDIE", r"RADIO\s*ICI\s+BRETAGNE",
        r"RADIO\s*ICI\s+AUVERGNE-RHÔNE-ALPES", r"RADIO\s*ICI\s+BOURGOGNE-FRANCHE-COMTÉ",
        r"RADIO\s*ICI\s+CENTRE-VAL\s+DE\s+LOIRE", r"RADIO\s*ICI\s+CORSE",
        r"RADIO\s*ICI\s+GRAND\s+EST", r"RADIO\s*ICI\s+ÎLE-DE-FRANCE",
        r"RADIO\s*ICI\s+OCCITANIE", r"RADIO\s*ICI\s+PAYS\s+DE\s+LA\s+LOIRE",
        r"RADIO\s*ICI\s+PROVENCE-ALPES-CÔTE\s+D'AZUR",
        r"RADIO\s+6", r"MONA\s+FM",
    ]
    national_patterns = [
        r"BULLETIN\s+EUROPE1\s+à\s+6h", r"BULLETIN\s+EUROPE1",
    ]
    station_patterns = [p for p in station_patterns if p not in national_patterns]
    for k in result.keys():
        if result[k] and isinstance(result[k], str):
            text = result[k]
            # Purge des noms de stations/clients administratifs
            for npat in national_patterns:
                text = re.sub(npat, "le pays", text, flags=re.IGNORECASE)
            for spat in station_patterns:
                text = re.sub(spat, "la région", text, flags=re.IGNORECASE)
            text = re.sub(r"sur\s+l'ensemble\s+de\s+la\s+zone\s+la\s+région", "sur la région", text, flags=re.IGNORECASE)
            text = re.sub(r"sur\s+la\s+zone\s+la\s+région", "sur la région", text, flags=re.IGNORECASE)
            # Censure des termes caniculaires
            text = text.replace("caniculaires", "très chauds").replace("Caniculaires", "Très chauds")
            text = text.replace("caniculaire", "très chaud").replace("Caniculaire", "Très chaud")
            text = text.replace("canicules", "fortes chaleurs").replace("Canicules", "Fortes chaleurs")
            text = text.replace("canicule", "forte chaleur").replace("Canicule", "Forte chaleur")
            # Purge des salutations et fioritures radiophoniques
            for pat in salut_patterns:
                text = re.sub(pat, "", text, flags=re.IGNORECASE)
            # Nettoyer un éventuel résidu d'accroche orale ('et ', 'et bienvenue...') en tête de texte
            text = re.sub(r"^(?:et\s+|mais\s+|ainsi\s+)", "", text.strip(), flags=re.IGNORECASE).strip()
            text = re.sub(r"^(?:bienvenue\s+(?:pour|sur|dans|à)[^.\n!?]*[.,!?]\s*)", "", text, flags=re.IGNORECASE).strip()
            text = re.sub(r"^(?:et\s+|mais\s+|ainsi\s+)", "", text, flags=re.IGNORECASE).strip()
            if text and text[0].islower():
                text = text[0].upper() + text[1:]
            result[k] = text.strip()


    # Merge with local fallback for any missing field or invalid date mention
    for k, v in result.items():
        word_count = len(v.strip().split()) if v else 0
        min_words = 5 if k in ["summaryLancement", "summaryLancement2", "forecastLancement"] else 20
        if not v or word_count < min_words:
            print(f"Warning: Field '{k}' missing or short ({word_count} words < {min_words}) from AI, filling with local fallback.")
            result[k] = local_fallback.get(k, "")
        elif k == "forecastRaw" and word_count < 90:
            print(f"Warning: Trend (forecastRaw) from AI was too short ({word_count} words < 120). Replacing with local fallback.")
            result[k] = local_fallback[k]


    # Attach dynamic phenomena, mountain, beach, and marine texts
    for extra_key in ["recordsRaw", "mountain", "mountainTitle", "beach", "marine"]:
        if extra_key in local_fallback:
            result[extra_key] = local_fallback[extra_key]

    # Inject real official Météo-France coastal marine bulletin
    try:
        from fetch_marine import get_marine_text_for_client
        official_marine = get_marine_text_for_client(client_name, day_offset, date_j1)
        if official_marine:
            result["marine"] = official_marine
            print(f" [fetch_marine] Bulletin officiel Météo-France injecté pour '{client_name}'")
    except Exception as e:
        print(f"Warning: fetch_marine failed: {e}")

    result["forecastTextRaw"] = result["forecastRaw"]
    print(f"✅ Texts generated & verified successfully for '{client_name}'.")
    return result
