import math
import os
import time
from datetime import date, datetime
from threading import Lock
from typing import Any
from zoneinfo import ZoneInfo

import requests
from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

BUCHAREST_TZ = ZoneInfo("Europe/Bucharest")

app = FastAPI(title="CTP Iași Live — Vine și pot urca?")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

TRANZY_API_KEY = os.getenv("TRANZY_API_KEY", "gdOz9FNi0Lcx5o7pG6JUUxpyc6oqklgKvprNmlRf").strip()
AGENCY_ID = os.getenv("TRANZY_AGENCY_ID", "1")
BASE_URL = "https://api.tranzy.ai/v1/opendata"
OSRM_ROUTE_URL = "https://router.project-osrm.org/route/v1/driving"
OSRM_NEAREST_URL = "https://router.project-osrm.org/nearest/v1/driving"

HEADERS = {
    "X-API-KEY": TRANZY_API_KEY,
    "X-Agency-Id": AGENCY_ID,
    "Accept": "application/json",
}

TIMP_STATIONARE_CAPAT_MIN = 8
IASI_CENTER = (47.165548, 27.580825)

VACANTE_2026_2027 = [
    ("Vacanță Semestrul I (iarnă)", date(2026, 12, 21), date(2027, 1, 3)),
    ("Vacanță Semestrul II (mai)", date(2027, 5, 3), date(2027, 5, 9)),
    ("Vacanță de vară", date(2027, 6, 28), date(2027, 9, 26)),
]

_LOCK = Lock()
_CACHE: dict[str, Any] = {
    "gtfs": {"ts": 0.0, "data": None},
    "vehicles": {"ts": 0.0, "data": []},
    "weather": {"ts": 0.0, "ploaie": False},
    "osrm_geom": {},
    "snapped_stops": {},
}

GTFS_TTL = 1800.0
VEHICLES_TTL = 7.0


def line_sort_key(short_name: str) -> tuple[int, int, str]:
    s = str(short_name or "").strip()
    digits = "".join(ch for ch in s if ch.isdigit())
    num = int(digits) if digits else 9999
    is_special = 0 if digits else 1
    return (is_special, num, s)


def infer_poi_tags(stop_name: str) -> set[str]:
    low = stop_name.lower()
    tags: set[str] = set()
    if any(k in low for k in ("universit", "copou", "tudor", "eminescu", "stadion", "agronom", "umf", "politeh")):
        tags.add("univ")
    if any(k in low for k in ("liceu", "școal", "scoal", "colegiu", "seminar", "triumf", "coșbuc", "cosbuc")):
        tags.add("scoli")
    if any(k in low for k in ("unirii", "independen", "palas", "podu roș", "podu ros", "gară", "gara", "centru", "târgu cucu", "targu cucu")):
        tags.add("centru")
    if any(k in low for k in ("spital", "spiridon", "recuperare", "parhon", "maternit", "oncolog")):
        tags.add("spitale")
    if any(k in low for k in ("piaț", "piat", "nicolina", "alexandru", "zimbru", "minerva", "dacia")):
        tags.add("piete")
    return tags


def detalii_capacitate_vehicul(label_raw: Any, route_type: Any = 3) -> dict[str, Any]:
    digits = "".join(ch for ch in str(label_raw or "") if ch.isdigit())
    nr = int(digits) if digits else 0
    try:
        rtype = int(route_type) if route_type is not None else 3
    except Exception:
        rtype = 3

    if rtype == 0 or (200 <= nr <= 499) or (2000 <= nr <= 2999):
        return {
            "categorie": "TRAMVAI",
            "tip_scurt": "Tramvai",
            "model": "Tramvai CTP Iași (Bozankaya / PESA / GT4)",
            "locuri_scaune": 42,
            "capacitate_totala": 150,
        }

    if 1900 <= nr <= 1999:
        return {
            "categorie": "MARE",
            "tip_scurt": "Autobuz mare (12m)",
            "model": "ZTE Granton Electric (12m)",
            "locuri_scaune": 29,
            "capacitate_totala": 88,
        }
    if 1800 <= nr <= 1899:
        return {
            "categorie": "MARE",
            "tip_scurt": "Autobuz mare (12m)",
            "model": "Solaris Urbino 12 Electric",
            "locuri_scaune": 27,
            "capacitate_totala": 88,
        }
    if 1600 <= nr <= 1799:
        return {
            "categorie": "MARE",
            "tip_scurt": "Autobuz mare (12m)",
            "model": "Isuzu Citiport 12m",
            "locuri_scaune": 28,
            "capacitate_totala": 96,
        }
    if (1500 <= nr <= 1599) or (1200 <= nr <= 1299):
        return {
            "categorie": "MARE",
            "tip_scurt": "Autobuz mare (12-18m)",
            "model": "MAN Lion's City",
            "locuri_scaune": 32,
            "capacitate_totala": 100,
        }
    if 1400 <= nr <= 1499:
        return {
            "categorie": "MIC",
            "tip_scurt": "Autobuz mic / Midibus (8-9m)",
            "model": "Isuzu NovoCiti / Midibus",
            "locuri_scaune": 22,
            "capacitate_totala": 55,
        }
    if 1100 <= nr <= 1199:
        return {
            "categorie": "MIC",
            "tip_scurt": "Microbuz (6-7m)",
            "model": "Mercedes Sprinter / Karsan",
            "locuri_scaune": 15,
            "capacitate_totala": 24,
        }
    return {
        "categorie": "MARE",
        "tip_scurt": "Autobuz standard (12m)",
        "model": "Autobuz CTP Iași (12m)",
        "locuri_scaune": 28,
        "capacitate_totala": 90,
    }


def evalueaza_ocupare_vehicul(calatori_estimati: int, info_vehicul: dict[str, Any]) -> dict[str, Any]:
    cap = info_vehicul["capacitate_totala"]
    scaune = info_vehicul["locuri_scaune"]
    prag_inghesuit = max(scaune + 6, round(cap * 0.82))

    grad_procent = max(5, min(99, round((calatori_estimati / cap) * 100)))
    locuri_totale_ramase = max(0, cap - calatori_estimati)
    locuri_scaune_ramase = max(0, scaune - calatori_estimati)

    if locuri_scaune_ramase >= 5:
        status_locuri = f"~{locuri_scaune_ramase} locuri pe scaune libere"
        are_locuri = True
    elif locuri_scaune_ramase >= 1:
        status_locuri = f"Ultimele ~{locuri_scaune_ramase} scaune libere + loc în picioare"
        are_locuri = True
    elif calatori_estimati < prag_inghesuit and locuri_totale_ramase >= 12:
        status_locuri = f"Fără scaune libere, ~{locuri_totale_ramase} locuri în picioare"
        are_locuri = True
    elif locuri_totale_ramase >= 4:
        status_locuri = f"Foarte aglomerat / înghesuială (~{locuri_totale_ramase} locuri libere)"
        are_locuri = False
    else:
        status_locuri = "Plin / înghesuială mare"
        are_locuri = False

    return {
        "grad_ocupare_procent": grad_procent,
        "calatori_estimati": calatori_estimati,
        "locuri_scaune_ramase": locuri_scaune_ramase,
        "locuri_totale_ramase": locuri_totale_ramase,
        "status_locuri": status_locuri,
        "are_locuri": are_locuri,
    }


def verifica_vacanta_auto(now: datetime) -> tuple[bool, str | None]:
    zi = now.date()
    for nume, start_d, end_d in VACANTE_2026_2027:
        if start_d <= zi <= end_d:
            return True, nume
    if zi.month in (7, 8):
        return True, "Vacanță de vară"
    return False, None


def este_perioada_cursuri_auto(now: datetime) -> bool:
    este_vacanta, _ = verifica_vacanta_auto(now)
    return not este_vacanta and now.weekday() < 5


def este_ploaie_sau_ninsoare_auto() -> bool:
    now_ts = time.monotonic()
    if _CACHE["weather"]["ts"] and (now_ts - _CACHE["weather"]["ts"]) < 600:
        return _CACHE["weather"]["ploaie"]

    ploaie = False
    try:
        r = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": 47.1625,
                "longitude": 27.5889,
                "current": "precipitation,rain,snowfall,weather_code",
                "timezone": "Europe/Bucharest",
            },
            timeout=5,
        )
        if r.status_code == 200:
            cur = r.json().get("current") or {}
            prec = float(cur.get("precipitation") or 0)
            rain = float(cur.get("rain") or 0)
            snow = float(cur.get("snowfall") or 0)
            code = int(cur.get("weather_code") or 0)
            ploaie = (prec > 0.05) or (rain > 0.05) or (snow > 0.05) or (code >= 51)
    except Exception:
        pass

    _CACHE["weather"] = {"ts": now_ts, "ploaie": ploaie}
    return ploaie


def distanta_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2
    )
    a = max(0.0, min(1.0, a))
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def get_gtfs_network() -> dict[str, Any]:
    now = time.monotonic()
    with _LOCK:
        cached = _CACHE["gtfs"]["data"]
        if cached is not None and (now - _CACHE["gtfs"]["ts"]) < GTFS_TTL:
            return cached

    routes_resp = requests.get(f"{BASE_URL}/routes", headers=HEADERS, timeout=12)
    routes_resp.raise_for_status()
    routes_raw = routes_resp.json()

    stops_resp = requests.get(f"{BASE_URL}/stops", headers=HEADERS, timeout=12)
    stops_resp.raise_for_status()
    stops_raw = stops_resp.json()

    trips_resp = requests.get(f"{BASE_URL}/trips", headers=HEADERS, timeout=12)
    trips_resp.raise_for_status()
    trips_raw = trips_resp.json()

    stop_times_resp = requests.get(f"{BASE_URL}/stop_times", headers=HEADERS, timeout=20)
    stop_times_resp.raise_for_status()
    stop_times_raw = stop_times_resp.json()

    stops_by_id: dict[str, dict[str, Any]] = {}
    for s in stops_raw:
        sid = str(s.get("stop_id") or s.get("id") or "").strip()
        lat = s.get("stop_lat") if s.get("stop_lat") is not None else s.get("latitude")
        lon = s.get("stop_lon") if s.get("stop_lon") is not None else s.get("longitude")
        if not sid or lat is None or lon is None:
            continue
        stops_by_id[sid] = {
            "id": sid,
            "nume": str(s.get("stop_name") or f"Stație {sid}").strip(),
            "lat": float(lat),
            "lon": float(lon),
        }

    routes_by_id: dict[str, dict[str, Any]] = {}
    for r in routes_raw:
        rid = str(r.get("route_id") or r.get("id") or "").strip()
        short = str(r.get("route_short_name") or "").strip()
        if not rid or not short:
            continue
        routes_by_id[rid] = {
            "route_id": rid,
            "short_name": short,
            "long_name": str(r.get("route_long_name") or "").strip(),
            "route_type": r.get("route_type", 3),
            "directions": {},
            "trip_to_dir": {},
        }

    st_by_trip: dict[str, list[tuple[int, str]]] = {}
    for st in stop_times_raw:
        tid = str(st.get("trip_id") or "").strip()
        sid = str(st.get("stop_id") or "").strip()
        if not tid or sid not in stops_by_id:
            continue
        try:
            seq = int(st.get("stop_sequence", 0))
        except Exception:
            seq = 0
        st_by_trip.setdefault(tid, []).append((seq, sid))

    for tid in st_by_trip:
        st_by_trip[tid].sort(key=lambda x: x[0])

    trips_by_route_dir: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for t in trips_raw:
        rid = str(t.get("route_id") or "").strip()
        tid = str(t.get("trip_id") or t.get("id") or "").strip()
        if rid not in routes_by_id or not tid:
            continue
        dir_raw = t.get("direction_id")
        dir_key = "dir_1" if str(dir_raw).strip() == "1" or tid.endswith("_1") else "dir_0"
        routes_by_id[rid]["trip_to_dir"][tid] = dir_key
        trips_by_route_dir.setdefault((rid, dir_key), []).append(t)

    for (rid, dir_key), t_list in trips_by_route_dir.items():
        best_stops: list[dict[str, Any]] = []
        best_headsign = ""
        for t in t_list:
            tid = str(t.get("trip_id") or t.get("id") or "").strip()
            seq_sids = st_by_trip.get(tid, [])
            if len(seq_sids) > len(best_stops):
                best_stops = [stops_by_id[sid] for _, sid in seq_sids]
                best_headsign = str(t.get("trip_headsign") or "").strip()

        if len(best_stops) >= 2:
            start_name = best_stops[0]["nume"]
            end_name = best_headsign or best_stops[-1]["nume"]
            label = f"{start_name} → {end_name}" if start_name.lower() != end_name.lower() else end_name
            routes_by_id[rid]["directions"][dir_key] = {
                "key": dir_key,
                "label": label,
                "stops": best_stops,
            }

    valid_routes = {
        rid: rdata
        for rid, rdata in routes_by_id.items()
        if rdata["directions"]
    }

    sorted_lines = sorted(
        [
            {
                "route_id": r["route_id"],
                "short_name": r["short_name"],
                "long_name": r["long_name"],
                "route_type": r["route_type"],
                "directions": [
                    {
                        "key": d["key"],
                        "label": d["label"],
                        "stops": [
                            {"index": i + 1, "id": s["id"], "nume": s["nume"], "lat": s["lat"], "lon": s["lon"]}
                            for i, s in enumerate(d["stops"])
                        ],
                    }
                    for d in sorted(r["directions"].values(), key=lambda x: x["key"])
                ],
            }
            for r in valid_routes.values()
        ],
        key=lambda x: line_sort_key(x["short_name"]),
    )

    bundle = {
        "routes_by_id": valid_routes,
        "lines_list": sorted_lines,
        "stops_by_id": stops_by_id,
    }
    with _LOCK:
        _CACHE["gtfs"] = {"ts": time.monotonic(), "data": bundle}
    return bundle


def get_vehicles_live() -> list[dict[str, Any]]:
    now = time.monotonic()
    with _LOCK:
        if _CACHE["vehicles"]["data"] and (now - _CACHE["vehicles"]["ts"]) < VEHICLES_TTL:
            return _CACHE["vehicles"]["data"]

    resp = requests.get(f"{BASE_URL}/vehicles", headers=HEADERS, timeout=10)
    resp.raise_for_status()
    items = resp.json()
    if isinstance(items, list):
        with _LOCK:
            _CACHE["vehicles"] = {"ts": time.monotonic(), "data": items}
        return items
    return []


def snap_coord_to_road(lat: float, lon: float) -> tuple[float, float]:
    key = (round(lat, 5), round(lon, 5))
    if key in _CACHE["snapped_stops"]:
        return _CACHE["snapped_stops"][key]
    try:
        r = requests.get(f"{OSRM_NEAREST_URL}/{lon},{lat}", params={"number": 1}, timeout=3)
        if r.status_code == 200:
            wps = r.json().get("waypoints") or []
            if wps and "location" in wps[0]:
                slon, slat = wps[0]["location"]
                res = (float(slat), float(slon))
                _CACHE["snapped_stops"][key] = res
                return res
    except Exception:
        pass
    _CACHE["snapped_stops"][key] = (lat, lon)
    return lat, lon


def get_road_geometry(route_id: str, dir_key: str, stops: list[dict[str, Any]], route_type: Any) -> list[list[float]]:
    cache_key = f"{route_id}:{dir_key}"
    if cache_key in _CACHE["osrm_geom"]:
        return _CACHE["osrm_geom"][cache_key]

    fallback = [[s["lat"], s["lon"]] for s in stops]
    try:
        if int(route_type or 3) == 0:
            _CACHE["osrm_geom"][cache_key] = fallback
            return fallback
    except Exception:
        pass

    try:
        snapped = [snap_coord_to_road(s["lat"], s["lon"]) for s in stops]
        all_coords: list[list[float]] = []
        step = 11
        for start in range(0, len(snapped) - 1, step):
            chunk = snapped[start : start + 12]
            if len(chunk) < 2:
                continue
            lon_lat_str = ";".join(f"{pt[1]},{pt[0]}" for pt in chunk)
            r = requests.get(
                f"{OSRM_ROUTE_URL}/{lon_lat_str}",
                params={"overview": "simplified", "geometries": "geojson"},
                timeout=6,
            )
            if r.status_code != 200:
                _CACHE["osrm_geom"][cache_key] = fallback
                return fallback
            routes = r.json().get("routes") or []
            if not routes:
                _CACHE["osrm_geom"][cache_key] = fallback
                return fallback
            lat_lon_chunk = [[pt[1], pt[0]] for pt in routes[0]["geometry"]["coordinates"]]
            if all_coords and lat_lon_chunk:
                lat_lon_chunk = lat_lon_chunk[1:]
            all_coords.extend(lat_lon_chunk)

        if len(all_coords) >= 2:
            _CACHE["osrm_geom"][cache_key] = all_coords
            return all_coords
    except Exception:
        pass

    _CACHE["osrm_geom"][cache_key] = fallback
    return fallback


def proiectie_pe_traseu(lat: float, lon: float, stops: list[dict[str, Any]]) -> tuple[float, float]:
    best_dist = float("inf")
    best_prog = 0.0

    for i in range(len(stops) - 1):
        lat1, lon1 = stops[i]["lat"], stops[i]["lon"]
        lat2, lon2 = stops[i + 1]["lat"], stops[i + 1]["lon"]
        dx = lat2 - lat1
        dy = lon2 - lon1
        seg_len_sq = dx * dx + dy * dy
        t = 0.0 if seg_len_sq == 0 else max(0.0, min(1.0, ((lat - lat1) * dx + (lon - lon1) * dy) / seg_len_sq))
        proj_lat = lat1 + t * dx
        proj_lon = lon1 + t * dy
        d = distanta_km(lat, lon, proj_lat, proj_lon)
        if d < best_dist:
            best_dist = d
            best_prog = float(i) + t

    return best_prog, best_dist


def distanta_pe_traseu_km(bus_prog: float, target_idx: int, stops: list[dict[str, Any]]) -> float:
    if bus_prog >= target_idx:
        return 0.05
    seg_i = max(0, int(math.floor(bus_prog)))
    frac = max(0.0, min(1.0, bus_prog - seg_i))

    total = 0.0
    if seg_i < target_idx:
        d_seg = distanta_km(
            stops[seg_i]["lat"], stops[seg_i]["lon"],
            stops[seg_i + 1]["lat"], stops[seg_i + 1]["lon"],
        )
        total += d_seg * (1.0 - frac)
        for k in range(seg_i + 1, target_idx):
            total += distanta_km(
                stops[k]["lat"], stops[k]["lon"],
                stops[k + 1]["lat"], stops[k + 1]["lon"],
            )
    return max(0.05, total)


def ajustare_poi_statie(nume_statie: str, ora_float: float, este_weekend: bool, cursuri: bool, ploaie: bool) -> float:
    poi = infer_poi_tags(nume_statie)
    if not poi:
        return 0.0
    delta = 0.0
    if "scoli" in poi and not este_weekend and cursuri:
        if (7.1 <= ora_float <= 8.3) or (12.0 <= ora_float <= 14.5):
            delta += 3.5
    if "univ" in poi and not este_weekend and cursuri and (7.75 <= ora_float <= 18.5):
        delta += 3.0
    if "centru" in poi:
        if (7.5 <= ora_float <= 9.0) or (16.2 <= ora_float <= 18.5):
            delta += 4.0 if not este_weekend else 2.0
        if ploaie:
            delta += 2.0
    if "spitale" in poi and not este_weekend and (7.5 <= ora_float <= 16.0):
        delta += 2.5
    if "piete" in poi and (8.0 <= ora_float <= 12.0):
        delta += 3.0
    return delta


def estimeaza_calatori_la_bord(
    bus_prog: float,
    ora_float: float,
    este_weekend: bool,
    ploaie: bool,
    cursuri: bool,
    stops: list[dict[str, Any]],
) -> int:
    n_stops = len(stops)
    pasi_intregi = max(0, min(n_stops - 1, int(math.floor(bus_prog))))
    frac = max(0.0, min(1.0, bus_prog - pasi_intregi))

    if este_weekend:
        mult_ora = 0.55 + 0.45 * math.exp(-((ora_float - 14.5) ** 2) / (2 * 3.5**2))
        calatori = 10.0 * mult_ora
        for k in range(pasi_intregi):
            poi_b = ajustare_poi_statie(stops[k]["nume"], ora_float, este_weekend, cursuri, ploaie)
            calatori = max(4.0, calatori + 2.0 * mult_ora + poi_b * 0.5)
        if ploaie:
            calatori += 10.0
        return max(4, round(calatori))

    unda_dim = math.exp(-((ora_float - 7.65) ** 2) / (2 * 0.85**2))
    unda_pranz = math.exp(-((ora_float - 13.5) ** 2) / (2 * 1.4**2))
    unda_seara = math.exp(-((ora_float - 17.3) ** 2) / (2 * 1.25**2))
    calatori = 6.0 + 20.0 * unda_dim + 8.0 * unda_pranz + 14.0 * unda_seara

    def flux_seg(idx: int) -> float:
        ratio = idx / max(1, n_stops - 1)
        poi_d = ajustare_poi_statie(stops[min(idx, n_stops - 1)]["nume"], ora_float, este_weekend, cursuri, ploaie)
        if ratio <= 0.25:
            urcari = 9.0 + 14.0 * unda_dim + 6.0 * unda_seara
            coborari = 1.5
        elif ratio <= 0.65:
            urcari = 6.5 + 8.0 * unda_dim + 8.0 * unda_seara
            coborari = 4.5 + 4.0 * unda_dim
        else:
            urcari = 3.0 + 4.0 * unda_seara
            coborari = 6.0 + 5.0 * unda_dim
        if not cursuri:
            urcari *= 0.72
        return (urcari + poi_d) - coborari

    for k in range(pasi_intregi):
        calatori = max(4.0, calatori + flux_seg(k))
    if frac > 0:
        calatori = max(4.0, calatori + frac * flux_seg(pasi_intregi))
    if ploaie:
        calatori += 12.0
    return max(5, round(calatori))


@app.get("/")
def serve_frontend() -> FileResponse:
    return FileResponse("index.html", media_type="text/html")


@app.get("/api/iasi/linii")
def get_toate_liniile() -> dict[str, Any]:
    try:
        net = get_gtfs_network()
        return {"ok": True, "linii": net["lines_list"]}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "linii": []}


@app.get("/api/iasi/traseu")
def get_traseu_linie(
    route_id: str = Query(...),
    directie: str = Query(default="dir_0"),
) -> dict[str, Any]:
    try:
        net = get_gtfs_network()
        route = net["routes_by_id"].get(str(route_id).strip())
        if not route:
            return {"ok": False, "error": "Ruta nu a fost găsită."}
        dir_obj = route["directions"].get(directie) or next(iter(route["directions"].values()))
        stops = dir_obj["stops"]
        coords = get_road_geometry(route["route_id"], dir_obj["key"], stops, route["route_type"])
        return {
            "ok": True,
            "route_id": route["route_id"],
            "short_name": route["short_name"],
            "directie": dir_obj["key"],
            "puncte": coords,
            "statii_aliniate": [
                {"index": i + 1, "id": s["id"], "nume": s["nume"], "lat": s["lat"], "lon": s["lon"]}
                for i, s in enumerate(stops)
            ],
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.get("/api/iasi/status")
def status_linie_iasi(
    route_id: str | None = Query(default=None),
    linie: str | None = Query(default=None),
    directie: str = Query(default="dir_0"),
    statie: str | None = Query(default=None),
    ploaie: bool | None = Query(default=None),
    cursuri: bool | None = Query(default=None),
) -> dict[str, Any]:
    now = datetime.now(BUCHAREST_TZ)
    ora_float = now.hour + now.minute / 60.0
    este_weekend = now.weekday() >= 5
    este_vacanta, nume_vacanta = verifica_vacanta_auto(now)
    ploaie_ef = este_ploaie_sau_ninsoare_auto() if ploaie is None else ploaie
    cursuri_ef = este_perioada_cursuri_auto(now) if cursuri is None else cursuri

    try:
        net = get_gtfs_network()
        routes_by_id = net["routes_by_id"]

        selected_route = None
        if route_id and str(route_id).strip() in routes_by_id:
            selected_route = routes_by_id[str(route_id).strip()]
        elif linie:
            target_short = str(linie).strip().lower()
            selected_route = next(
                (r for r in routes_by_id.values() if r["short_name"].lower() == target_short),
                None,
            )
        if not selected_route:
            selected_route = next(
                (r for r in routes_by_id.values() if r["short_name"] == "36"),
                next(iter(routes_by_id.values()), None),
            )
        if not selected_route:
            return {"ok": False, "error": "Nu există rute active în Tranzy."}

        rid = selected_route["route_id"]
        dir_obj = selected_route["directions"].get(directie) or next(iter(selected_route["directions"].values()))
        dir_key = dir_obj["key"]
        stops = dir_obj["stops"]

        target_idx = 0
        if statie:
            st_clean = str(statie).strip()
            for i, s in enumerate(stops):
                if s["id"] == st_clean or s["nume"].lower() == st_clean.lower():
                    target_idx = i
                    break
        target_stop = stops[target_idx]

        vehicles = get_vehicles_live()
        route_vehicles = [v for v in vehicles if str(v.get("route_id", "")).strip() == rid]

        trip_to_dir = selected_route["trip_to_dir"]
        lista_filtrata: list[dict[str, Any]] = []
        toate_pe_ruta: list[dict[str, Any]] = []

        for idx, b in enumerate(route_vehicles):
            lat = b.get("latitude") if b.get("latitude") is not None else b.get("lat")
            lon = b.get("longitude") if b.get("longitude") is not None else b.get("lon")
            if lat is None or lon is None:
                continue
            lat_f, lon_f = float(lat), float(lon)

            tid = str(b.get("trip_id") or "").strip()
            bus_dir = trip_to_dir.get(tid)
            if bus_dir is None:
                if tid.endswith("_1"):
                    bus_dir = "dir_1"
                elif tid.endswith("_0"):
                    bus_dir = "dir_0"

            label_val = b.get("label") or b.get("id") or idx
            info_cap = detalii_capacitate_vehicul(label_val, selected_route["route_type"])
            bus_prog, off_route_km = proiectie_pe_traseu(lat_f, lon_f, stops)
            d_km = distanta_pe_traseu_km(bus_prog, target_idx, stops)

            speed_raw = b.get("speed") or 0
            viteza_ef = max(12.0, min(28.0, float(speed_raw) if speed_raw > 5 else 18.0))
            eta_mers_min = max(1, round((d_km / viteza_ef) * 60))
            in_capat_plecare = (bus_prog <= 0.35) and (target_idx > 0)
            stationare_min = TIMP_STATIONARE_CAPAT_MIN if in_capat_plecare else 0
            eta_min = eta_mers_min + stationare_min

            entry = {
                "id": str(b.get("id") or label_val),
                "label": str(label_val),
                "trip_id": tid,
                "directie": bus_dir or dir_key,
                "lat": lat_f,
                "lon": lon_f,
                "distanta_km": round(d_km, 2),
                "eta_min": eta_min,
                "stationare_capat_min": stationare_min,
                "in_capat_plecare": in_capat_plecare,
                "_prog": bus_prog,
                **info_cap,
            }
            toate_pe_ruta.append(entry)

            if bus_dir is not None and bus_dir != dir_key:
                continue
            if bus_dir is None and off_route_km > 0.85:
                continue
            if bus_prog > target_idx + 0.35:
                continue

            lista_filtrata.append(entry)

        lista_filtrata.sort(key=lambda x: x["eta_min"])

        for idx_bus, bus_item in enumerate(lista_filtrata):
            prog_la_statie = max(bus_item["_prog"], float(target_idx))
            calatori_bus = estimeaza_calatori_la_bord(
                bus_prog=prog_la_statie,
                ora_float=ora_float,
                este_weekend=este_weekend,
                ploaie=ploaie_ef,
                cursuri=cursuri_ef,
                stops=stops,
            )
            if idx_bus > 0:
                prev_bus = lista_filtrata[idx_bus - 1]
                gap_min = max(1, bus_item["eta_min"] - prev_bus["eta_min"])
                factor_gap = min(1.0, 0.55 + (gap_min / 15.0) * 0.45)
                calatori_bus = max(5, round(calatori_bus * factor_gap))

            ocup = evalueaza_ocupare_vehicul(calatori_bus, bus_item)
            bus_item.update(ocup)
            bus_item.pop("_prog", None)

        for item in toate_pe_ruta:
            item.pop("_prog", None)
            if "grad_ocupare_procent" not in item:
                ocup = evalueaza_ocupare_vehicul(
                    estimeaza_calatori_la_bord(float(target_idx), ora_float, este_weekend, ploaie_ef, cursuri_ef, stops),
                    item,
                )
                item.update(ocup)

        primul = lista_filtrata[0] if lista_filtrata else None
        al_doilea = lista_filtrata[1] if len(lista_filtrata) > 1 else None
        short_name = selected_route["short_name"]

        scor_primul = (
            primul["grad_ocupare_procent"]
            if primul
            else evalueaza_ocupare_vehicul(
                estimeaza_calatori_la_bord(float(target_idx), ora_float, este_weekend, ploaie_ef, cursuri_ef, stops),
                detalii_capacitate_vehicul("1900", selected_route["route_type"]),
            )["grad_ocupare_procent"]
        )

        if (
            primul
            and al_doilea
            and (not primul["are_locuri"] or scor_primul >= 78)
            and (al_doilea["eta_min"] - primul["eta_min"]) <= 8
            and (al_doilea["are_locuri"] or al_doilea["grad_ocupare_procent"] < scor_primul - 10)
        ):
            decizie = "ASTEAPTA URMATORUL"
        elif primul:
            decizie = "URCA ACUM"
        else:
            decizie = "NICIUN BUS PE SENS"

        return {
            "ok": True,
            "route_id": rid,
            "linie": short_name,
            "directie": dir_key,
            "sens_label": dir_obj["label"],
            "statie": target_stop["nume"],
            "statie_id": target_stop["id"],
            "statie_coords": {"lat": target_stop["lat"], "lon": target_stop["lon"]},
            "data_locala": now.strftime("%Y-%m-%d"),
            "ora_locala": now.strftime("%H:%M:%S"),
            "este_weekend": este_weekend,
            "este_vacanta": este_vacanta,
            "nume_vacanta": nume_vacanta,
            "ploaie": ploaie_ef,
            "cursuri": cursuri_ef,
            "autobuze_active_sens": len(lista_filtrata),
            "total_autobuze_linie": len(toate_pe_ruta),
            "scor_aglomeratie": scor_primul,
            "decizie": decizie,
            "primul_autobuz": primul,
            "al_doilea_autobuz": al_doilea,
            "toate_autobuzele_sens": lista_filtrata,
            "toate_autobuzele_traseu": toate_pe_ruta,
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
