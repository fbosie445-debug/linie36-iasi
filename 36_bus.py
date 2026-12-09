import math
import os
from datetime import date, datetime
from pathlib import Path
import requests
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

app = FastAPI(title="Linia 36 Iasi — Live + Predictie Aglomeratie")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

TRANZY_API_KEY = os.getenv("TRANZY_API_KEY", "gdOz9FNi0Lcx5o7pG6JUUxpyc6oqklgKvprNmlRf")
AGENCY_ID = os.getenv("TRANZY_AGENCY_ID", "1")
BASE_URL = "https://api.tranzy.ai/v1/opendata"
OSRM_ROUTE_URL = "https://router.project-osrm.org/route/v1/driving"
OSRM_NEAREST_URL = "https://router.project-osrm.org/nearest/v1/driving"

HEADERS = {
    "X-API-KEY": TRANZY_API_KEY,
    "X-Agency-Id": AGENCY_ID,
    "Accept": "application/json",
}

TIMP_STATIONARE_CAPAT_MIN = 10

COORDS_STATII = {
    "Rond Dacia": (47.168769, 27.540745),
    "Columnei": (47.166632, 27.545080),
    "Bicaz": (47.166691, 27.551989),
    "Zimbru": (47.166701, 27.556584),
    "Minerva": (47.163679, 27.563378),
    "Familial": (47.162381, 27.566124),
    "Pasaj Alexandru Cel Bun": (47.163125, 27.572862),
    "Gară": (47.165736, 27.571424),
    "Piața Unirii": (47.165548, 27.580825),
    "Piața Independenței": (47.167720, 27.581660),
    "Universitate": (47.175072, 27.572025),
    "Triumf": (47.177950, 27.568650),
    "George Coșbuc": (47.179850, 27.566950),
    "Piața Mihai Eminescu": (47.181550, 27.565350),
    "Stadion": (47.185804, 27.562981),
    "Rond Copou": (47.190952, 27.558539),
    "Casa Mihail Sadoveanu": (47.195618, 27.554505),
    "Str. Podgoriilor": (47.197098, 27.551984),
    "Liceul Agricol": (47.198578, 27.543519),
    "Seminarul Teologic": (47.200571, 27.538771),
    "Stațiunea Viticolă": (47.207000, 27.536900),
    "Breazu": (47.213800, 27.535100),
}

# Categorii de puncte de interes din jurul stațiilor pentru a rafina fluxul de urcări/coborâri
PROFIL_STATII_36 = {
    "Rond Dacia": {"piete"},
    "Columnei": set(),
    "Bicaz": set(),
    "Zimbru": {"piete"},
    "Minerva": {"piete"},
    "Familial": set(),
    "Pasaj Alexandru Cel Bun": {"centru"},
    "Gară": {"centru", "spitale"},
    "Piața Unirii": {"centru", "piete"},
    "Piața Independenței": {"centru", "univ", "spitale"},
    "Universitate": {"univ", "spitale"},
    "Triumf": {"scoli", "univ", "spitale"},
    "George Coșbuc": {"scoli", "univ"},
    "Piața Mihai Eminescu": {"univ"},
    "Stadion": {"univ"},
    "Rond Copou": {"univ"},
    "Casa Mihail Sadoveanu": set(),
    "Str. Podgoriilor": set(),
    "Liceul Agricol": {"scoli"},
    "Seminarul Teologic": {"scoli"},
    "Stațiunea Viticolă": set(),
    "Breazu": set(),
}

TRASEE_36 = {
    "dacia_breazu": [
        "Rond Dacia",
        "Columnei",
        "Bicaz",
        "Zimbru",
        "Minerva",
        "Familial",
        "Pasaj Alexandru Cel Bun",
        "Gară",
        "Piața Unirii",
        "Piața Independenței",
        "Universitate",
        "Triumf",
        "George Coșbuc",
        "Stadion",
        "Rond Copou",
        "Casa Mihail Sadoveanu",
        "Str. Podgoriilor",
        "Liceul Agricol",
        "Seminarul Teologic",
        "Stațiunea Viticolă",
        "Breazu",
    ],
    "breazu_dacia": [
        "Breazu",
        "Stațiunea Viticolă",
        "Seminarul Teologic",
        "Liceul Agricol",
        "Str. Podgoriilor",
        "Casa Mihail Sadoveanu",
        "Rond Copou",
        "Stadion",
        "George Coșbuc",
        "Triumf",
        "Universitate",
        "Piața Mihai Eminescu",
        "Gară",
        "Pasaj Alexandru Cel Bun",
        "Minerva",
        "Zimbru",
        "Bicaz",
        "Columnei",
        "Rond Dacia",
    ],
}

VACANTE_2026_2027 = [
    ("Vacanță Semestrul I (iarnă)", date(2026, 12, 21), date(2027, 1, 3)),
    ("Vacanță Semestrul II (mai)", date(2027, 5, 3), date(2027, 5, 9)),
    ("Vacanță de vară", date(2027, 6, 28), date(2027, 9, 26)),
]

_CACHE = {
    "route_36_id": None,
    "trip_directions": None,
    "weather": {"ts": 0.0, "ploaie": False},
    "osrm_geom": {},
    "snapped_stations": {},
}


def detalii_capacitate_autobuz(label_raw) -> dict:
    digits = "".join(ch for ch in str(label_raw or "") if ch.isdigit())
    nr = int(digits) if digits else 0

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
    if 1500 <= nr <= 1599 or 1200 <= nr <= 1299:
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


def evalueaza_ocupare_vehicul(calatori_estimati: int, info_vehicul: dict) -> dict:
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


def snap_coord_to_road(lat: float, lon: float) -> tuple[float, float]:
    try:
        r = requests.get(f"{OSRM_NEAREST_URL}/{lon},{lat}", params={"number": 1}, timeout=4)
        if r.status_code == 200:
            wps = r.json().get("waypoints") or []
            if wps and "location" in wps[0]:
                snapped_lon, snapped_lat = wps[0]["location"]
                return float(snapped_lat), float(snapped_lon)
    except Exception:
        pass
    return lat, lon


def get_snapped_stations_for_direction(directie: str) -> dict[str, tuple[float, float]]:
    if directie in _CACHE["snapped_stations"]:
        return _CACHE["snapped_stations"][directie]

    statii = TRASEE_36.get(directie, TRASEE_36["dacia_breazu"])
    snapped = {}
    for nume in statii:
        lat, lon = COORDS_STATII[nume]
        snapped[nume] = snap_coord_to_road(lat, lon)

    _CACHE["snapped_stations"][directie] = snapped
    return snapped


def get_road_geometry_for_direction(directie: str) -> list[list[float]]:
    if directie in _CACHE["osrm_geom"]:
        return _CACHE["osrm_geom"][directie]

    statii = TRASEE_36.get(directie, TRASEE_36["dacia_breazu"])
    snapped = get_snapped_stations_for_direction(directie)
    fallback_pts = [[snapped[s][0], snapped[s][1]] for s in statii]

    try:
        all_coords = []
        step = 9
        for start in range(0, len(statii) - 1, step):
            chunk = statii[start : start + 10]
            if len(chunk) < 2:
                continue
            lon_lat_str = ";".join(
                f"{snapped[s][1]},{snapped[s][0]}" for s in chunk
            )
            r = requests.get(
                f"{OSRM_ROUTE_URL}/{lon_lat_str}",
                params={"overview": "full", "geometries": "geojson"},
                timeout=8,
            )
            if r.status_code != 200:
                _CACHE["osrm_geom"][directie] = fallback_pts
                return fallback_pts
            data = r.json()
            routes = data.get("routes") or []
            if not routes:
                _CACHE["osrm_geom"][directie] = fallback_pts
                return fallback_pts
            geom_coords = routes[0]["geometry"]["coordinates"]
            lat_lon_chunk = [[pt[1], pt[0]] for pt in geom_coords]
            if all_coords and lat_lon_chunk:
                lat_lon_chunk = lat_lon_chunk[1:]
            all_coords.extend(lat_lon_chunk)

        if len(all_coords) >= 2:
            _CACHE["osrm_geom"][directie] = all_coords
            return all_coords
    except Exception:
        pass

    _CACHE["osrm_geom"][directie] = fallback_pts
    return fallback_pts


def verifica_vacanta_auto(now: datetime) -> tuple[bool, str | None]:
    zi = now.date()
    for nume, start_d, end_d in VACANTE_2026_2027:
        if start_d <= zi <= end_d:
            return True, nume
    if zi < date(2026, 9, 28) or zi > date(2027, 9, 26):
        if zi.month in (7, 8):
            return True, "Vacanță de vară"
    return False, None


def este_perioada_cursuri_auto(now: datetime) -> bool:
    este_vacanta, _ = verifica_vacanta_auto(now)
    if este_vacanta or now.weekday() >= 5:
        return False
    return True


def este_ploaie_sau_ninsoare_auto() -> bool:
    now_ts = datetime.now().timestamp()
    if now_ts - _CACHE["weather"]["ts"] < 600:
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
            timeout=6,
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
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(dlon / 2) ** 2
    )
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def get_route_36_id():
    if _CACHE["route_36_id"] is not None:
        return _CACHE["route_36_id"]
    resp = requests.get(f"{BASE_URL}/routes", headers=HEADERS, timeout=10)
    resp.raise_for_status()
    routes = resp.json()
    route_36 = next(
        (r for r in routes if str(r.get("route_short_name", "")).strip() == "36"),
        None,
    )
    if route_36:
        _CACHE["route_36_id"] = route_36.get("route_id")
    return _CACHE["route_36_id"]


def get_trip_direction_map(route_36_id):
    if _CACHE["trip_directions"] is not None:
        return _CACHE["trip_directions"]
    mapping = {}
    try:
        resp = requests.get(f"{BASE_URL}/trips", headers=HEADERS, timeout=8)
        if resp.status_code == 200:
            for t in resp.json():
                if t.get("route_id") != route_36_id:
                    continue
                tid = str(t.get("trip_id", ""))
                headsign = str(t.get("trip_headsign", "")).lower()
                dir_id = t.get("direction_id")
                if "breazu" in headsign:
                    mapping[tid] = "dacia_breazu"
                elif "dacia" in headsign:
                    mapping[tid] = "breazu_dacia"
                elif dir_id in (0, "0"):
                    mapping[tid] = "dacia_breazu"
                elif dir_id in (1, "1"):
                    mapping[tid] = "breazu_dacia"
    except Exception:
        pass
    _CACHE["trip_directions"] = mapping
    return mapping


def infer_bus_direction(trip_id, trip_map):
    if not trip_id:
        return None
    tid = str(trip_id).strip()
    if tid in trip_map:
        return trip_map[tid]
    if tid.endswith("_0"):
        return "dacia_breazu"
    if tid.endswith("_1"):
        return "breazu_dacia"
    return None


def proiectie_pe_traseu(lat: float, lon: float, statii_ordonate: list[str], coords_map: dict):
    pts = [coords_map[s] for s in statii_ordonate]
    best_dist = float("inf")
    best_prog = 0.0

    for i in range(len(pts) - 1):
        lat1, lon1 = pts[i]
        lat2, lon2 = pts[i + 1]
        dx = lat2 - lat1
        dy = lon2 - lon1
        seg_len_sq = dx * dx + dy * dy
        if seg_len_sq == 0:
            t = 0.0
        else:
            t = ((lat - lat1) * dx + (lon - lon1) * dy) / seg_len_sq
            t = max(0.0, min(1.0, t))
        proj_lat = lat1 + t * dx
        proj_lon = lon1 + t * dy
        d = distanta_km(lat, lon, proj_lat, proj_lon)
        if d < best_dist:
            best_dist = d
            best_prog = i + t

    return best_prog, best_dist


def distanta_pe_traseu_km(bus_prog: float, target_idx: int, statii_ordonate: list[str], coords_map: dict) -> float:
    if bus_prog >= target_idx:
        return 0.05
    pts = [coords_map[s] for s in statii_ordonate]
    seg_i = max(0, int(math.floor(bus_prog)))
    frac = max(0.0, min(1.0, bus_prog - seg_i))

    total = 0.0
    if seg_i < target_idx:
        d_seg = distanta_km(pts[seg_i][0], pts[seg_i][1], pts[seg_i + 1][0], pts[seg_i + 1][1])
        total += d_seg * (1.0 - frac)
        for k in range(seg_i + 1, target_idx):
            total += distanta_km(pts[k][0], pts[k][1], pts[k + 1][0], pts[k + 1][1])
    return max(0.05, total)


def ajustare_poi_statie(
    nume_statie: str,
    directie: str,
    ora_float: float,
    este_weekend: bool,
    cursuri: bool,
    ploaie: bool,
) -> float:
    """Ajustare suplimentară în număr de călători pe baza tipului de zonă din jurul stației."""
    poi = PROFIL_STATII_36.get(nume_statie, set())
    if not poi:
        return 0.0

    delta = 0.0

    # Școli: vârf dimineața devreme (07:10-08:15) și prânz/întoarcere (12:00-14:30) în zile de cursuri
    if "scoli" in poi and not este_weekend and cursuri:
        if 7.1 <= ora_float <= 8.3:
            delta += 4.5 if directie == "dacia_breazu" else 2.0
        elif 12.0 <= ora_float <= 14.5:
            delta += 3.5

    # Universități: flux activ în zilele de cursuri (07:45-18:30)
    if "univ" in poi and not este_weekend and cursuri:
        if 7.75 <= ora_float <= 18.5:
            delta += 3.0
        if 16.0 <= ora_float <= 18.2 and directie == "breazu_dacia":
            delta += 2.5

    # Centru: nod important la vârfuri și pe ploaie
    if "centru" in poi:
        if (7.5 <= ora_float <= 9.0) or (16.2 <= ora_float <= 18.5):
            delta += 4.0 if not este_weekend else 2.0
        if ploaie:
            delta += 2.0

    # Spitale: cerere relativ constantă pe parcursul zilei (07:30-16:00), inclusiv fără cursuri
    if "spitale" in poi and not este_weekend:
        if 7.5 <= ora_float <= 16.0:
            delta += 2.5

    # Piețe: dimineața (08:00-11:30) și sâmbătă/duminică
    if "piete" in poi:
        if 8.0 <= ora_float <= 11.5:
            delta += 3.5 if este_weekend else 2.5
        elif este_weekend and 9.0 <= ora_float <= 13.0:
            delta += 3.0

    return delta


def estimeaza_calatori_la_bord(
    bus_prog: float,
    directie: str,
    ora_float: float,
    este_weekend: bool,
    ploaie: bool,
    cursuri: bool,
    statii_ordonate: list[str],
) -> int:
    """
    Model cumulativ pe segmentele traseului + profilul POI al stațiilor parcurse.
    """
    if este_weekend:
        mult_ora = 0.55 + 0.45 * math.exp(-((ora_float - 14.5) ** 2) / (2 * 3.5**2))
        calatori = 10.0 * mult_ora
        pasi_intregi = max(0, min(len(statii_ordonate) - 1, int(math.floor(bus_prog))))
        frac = max(0.0, min(1.0, bus_prog - pasi_intregi))
        for k in range(pasi_intregi):
            poi_boost = ajustare_poi_statie(
                statii_ordonate[k], directie, ora_float, este_weekend, cursuri, ploaie
            )
            calatori = max(4.0, calatori + 2.2 * mult_ora + poi_boost * 0.5)
        if pasi_intregi < len(statii_ordonate):
            poi_boost_next = ajustare_poi_statie(
                statii_ordonate[pasi_intregi], directie, ora_float, este_weekend, cursuri, ploaie
            )
            calatori += frac * (2.2 * mult_ora + poi_boost_next * 0.5)
        if ploaie:
            calatori += 10
        return max(4, round(calatori))

    unda_dimineata = math.exp(-((ora_float - 7.65) ** 2) / (2 * 0.85**2))
    unda_pranz = math.exp(-((ora_float - 13.5) ** 2) / (2 * 1.4**2))
    unda_seara = math.exp(-((ora_float - 17.3) ** 2) / (2 * 1.25**2))

    calatori = 6.0 + 22.0 * unda_dimineata + 8.0 * unda_pranz + 14.0 * unda_seara

    pasi_intregi = max(0, min(len(statii_ordonate) - 1, int(math.floor(bus_prog))))
    frac = max(0.0, min(1.0, bus_prog - pasi_intregi))

    def flux_pe_segment(seg_idx: int) -> float:
        statie_curenta = statii_ordonate[min(seg_idx, len(statii_ordonate) - 1)]
        poi_delta = ajustare_poi_statie(
            statie_curenta, directie, ora_float, este_weekend, cursuri, ploaie
        )

        if directie == "dacia_breazu":
            if seg_idx <= 2:
                urcari = 12.0 + 20.0 * unda_dimineata + 6.0 * unda_seara
                coborari = 1.5
            elif seg_idx <= 7:
                urcari = 6.5 + 9.0 * unda_dimineata + 5.0 * unda_seara
                coborari = 3.5 + 3.0 * unda_seara
            elif seg_idx <= 10:
                urcari = 7.0 + 6.0 * unda_dimineata + 8.0 * unda_seara
                coborari = 6.0 + 7.0 * unda_dimineata
            elif seg_idx <= 14:
                urcari = 4.0 + 4.0 * unda_seara
                coborari = 5.5 + 5.0 * unda_dimineata
            else:
                urcari = 2.0
                coborari = 5.5 + 4.0 * unda_seara
        else:
            if seg_idx <= 5:
                urcari = 3.5 + 5.0 * unda_dimineata
                coborari = 2.0
            elif seg_idx <= 11:
                urcari = 7.5 + 6.0 * unda_dimineata + 12.0 * unda_seara
                coborari = 4.5
            else:
                urcari = 6.0 + 8.0 * unda_seara
                coborari = 6.5 + 5.0 * unda_dimineata

        if not cursuri:
            urcari *= 0.72

        return (urcari + poi_delta) - coborari

    for k in range(pasi_intregi):
        calatori = max(4.0, calatori + flux_pe_segment(k))

    if frac > 0:
        calatori = max(4.0, calatori + frac * flux_pe_segment(pasi_intregi))

    if ploaie:
        calatori += 12.0

    return max(5, round(calatori))


@app.get("/")
def serve_frontend():
    html_path = Path(__file__).with_name("index.html")
    return FileResponse(html_path)


@app.get("/api/linie36/traseu")
def get_traseu_pe_strazi(directie: str = "dacia_breazu"):
    if directie not in TRASEE_36:
        directie = "dacia_breazu"
    coords = get_road_geometry_for_direction(directie)
    snapped = get_snapped_stations_for_direction(directie)
    lista_nume = TRASEE_36[directie]
    return {
        "ok": True,
        "directie": directie,
        "puncte": coords,
        "statii_aliniate": [
            {
                "index": idx + 1,
                "nume": nume,
                "lat": snapped[nume][0],
                "lon": snapped[nume][1],
            }
            for idx, nume in enumerate(lista_nume)
        ],
    }


@app.get("/api/linie36/context")
def context_automat():
    now = datetime.now()
    este_vacanta, nume_vacanta = verifica_vacanta_auto(now)
    return {
        "ok": True,
        "data_locala": now.strftime("%Y-%m-%d"),
        "ora_locala": now.strftime("%H:%M:%S"),
        "este_weekend": now.weekday() >= 5,
        "este_vacanta": este_vacanta,
        "nume_vacanta": nume_vacanta,
        "ploaie_auto": este_ploaie_sau_ninsoare_auto(),
        "cursuri_auto": este_perioada_cursuri_auto(now),
    }


@app.get("/api/linie36/statii")
def get_statii(directie: str = "dacia_breazu"):
    if directie not in TRASEE_36:
        directie = "dacia_breazu"
    lista_nume = TRASEE_36[directie]
    snapped = get_snapped_stations_for_direction(directie)
    return {
        "ok": True,
        "directie": directie,
        "statii": [
            {
                "index": idx + 1,
                "nume": nume,
                "lat": snapped[nume][0],
                "lon": snapped[nume][1],
            }
            for idx, nume in enumerate(lista_nume)
        ],
    }


@app.get("/api/linie36/status")
def status_linia_36(
    statie: str = "Universitate",
    directie: str = "dacia_breazu",
    ploaie: bool | None = None,
    cursuri: bool | None = None,
):
    now = datetime.now()
    ora_float = now.hour + now.minute / 60.0
    este_weekend = now.weekday() >= 5
    este_vacanta, nume_vacanta = verifica_vacanta_auto(now)

    ploaie_ef = este_ploaie_sau_ninsoare_auto() if ploaie is None else ploaie
    cursuri_ef = este_perioada_cursuri_auto(now) if cursuri is None else cursuri

    if directie not in TRASEE_36:
        directie = "dacia_breazu"

    statii_ordonate = TRASEE_36[directie]
    coords_map = get_snapped_stations_for_direction(directie)
    if statie not in statii_ordonate:
        statie = statii_ordonate[0]
    target_idx = statii_ordonate.index(statie)

    try:
        route_36_id = get_route_36_id()
        if not route_36_id:
            return {"ok": False, "error": "Nu am gasit route_id pentru linia 36."}

        trip_map = get_trip_direction_map(route_36_id)

        resp = requests.get(f"{BASE_URL}/vehicles", headers=HEADERS, timeout=10)
        resp.raise_for_status()
        vehicles = resp.json()

        buses = [v for v in vehicles if v.get("route_id") == route_36_id]
        lat_s, lon_s = coords_map[statie]

        lista_filtrata = []
        total_36_pe_traseu = 0

        for b in buses:
            lat = b.get("latitude")
            lon = b.get("longitude")
            if lat is None or lon is None:
                continue
            lat = float(lat)
            lon = float(lon)
            total_36_pe_traseu += 1

            bus_dir = infer_bus_direction(b.get("trip_id"), trip_map)
            if bus_dir is not None and bus_dir != directie:
                continue

            bus_prog, off_route_km = proiectie_pe_traseu(lat, lon, statii_ordonate, coords_map)

            if bus_dir is None and off_route_km > 0.8:
                continue

            if bus_prog > target_idx + 0.35:
                continue

            d_km = distanta_pe_traseu_km(bus_prog, target_idx, statii_ordonate, coords_map)
            speed_raw = b.get("speed") or 0
            viteza_ef = max(
                12.0, min(28.0, float(speed_raw) if speed_raw > 5 else 18.0)
            )
            eta_mers_min = max(1, round((d_km / viteza_ef) * 60))

            in_capat_plecare = (bus_prog <= 0.35) and (target_idx > 0)
            stationare_min = TIMP_STATIONARE_CAPAT_MIN if in_capat_plecare else 0
            eta_min = eta_mers_min + stationare_min

            label_val = b.get("label") or b.get("id")
            info_cap = detalii_capacitate_autobuz(label_val)

            lista_filtrata.append({
                "id": b.get("id"),
                "label": label_val,
                "trip_id": b.get("trip_id"),
                "directie_detectata": bus_dir or directie,
                "lat": lat,
                "lon": lon,
                "speed_kmh": speed_raw,
                "distanta_km": round(d_km, 2),
                "eta_min": eta_min,
                "stationare_capat_min": stationare_min,
                "in_capat_plecare": in_capat_plecare,
                "timestamp": b.get("timestamp"),
                "_prog": bus_prog,
                **info_cap,
            })

        lista_filtrata.sort(key=lambda x: x["eta_min"])

        for idx_bus, bus_item in enumerate(lista_filtrata):
            prog_la_statie = max(bus_item["_prog"], float(target_idx))
            calatori_bus = estimeaza_calatori_la_bord(
                bus_prog=prog_la_statie,
                directie=directie,
                ora_float=ora_float,
                este_weekend=este_weekend,
                ploaie=ploaie_ef,
                cursuri=cursuri_ef,
                statii_ordonate=statii_ordonate,
            )
            if idx_bus > 0:
                prev_bus = lista_filtrata[idx_bus - 1]
                gap_min = max(1, bus_item["eta_min"] - prev_bus["eta_min"])
                factor_gap = min(1.0, 0.55 + (gap_min / 15.0) * 0.45)
                calatori_bus = max(5, round(calatori_bus * factor_gap))

            ocup = evalueaza_ocupare_vehicul(calatori_bus, bus_item)
            bus_item.update(ocup)
            bus_item.pop("_prog", None)

        primul = lista_filtrata[0] if len(lista_filtrata) >= 1 else None
        al_doilea = lista_filtrata[1] if len(lista_filtrata) >= 2 else None

        prog_fallback = max(float(target_idx), 3.0 if statie == "Zimbru" else float(target_idx))
        scor_primul = (
            primul["grad_ocupare_procent"]
            if primul
            else evalueaza_ocupare_vehicul(
                estimeaza_calatori_la_bord(
                    prog_fallback,
                    directie,
                    ora_float,
                    este_weekend,
                    ploaie_ef,
                    cursuri_ef,
                    statii_ordonate,
                ),
                detalii_capacitate_autobuz("1900"),
            )["grad_ocupare_procent"]
        )
        scor_al_doilea = al_doilea["grad_ocupare_procent"] if al_doilea else None

        sens_label = "Dacia -> Breazu" if directie == "dacia_breazu" else "Breazu -> Dacia"

        if (
            primul
            and al_doilea
            and (not primul["are_locuri"] or scor_primul >= 78)
            and (al_doilea["eta_min"] - primul["eta_min"]) <= 8
            and (al_doilea["are_locuri"] or al_doilea["grad_ocupare_procent"] < scor_primul - 10)
        ):
            decizie = "ASTEAPTA URMATORUL"
            motiv = (
                f"Primul 36 (#{primul['label']} — {primul['tip_scurt']}, {primul['capacitate_totala']} locuri) "
                f"vine in ~{primul['eta_min']} min (~{scor_primul}%, {primul['status_locuri']}), "
                f"iar al doilea (#{al_doilea['label']}) vine in ~{al_doilea['eta_min']} min (~{scor_al_doilea}%, {al_doilea['status_locuri']})."
            )
        elif primul:
            decizie = "URCA ACUM"
            extra_capat = " (include ~10 min stationare la capat)" if primul["in_capat_plecare"] else ""
            motiv = (
                f"Vehicul #{primul['label']} ({primul['model']}, {primul['capacitate_totala']} locuri): "
                f"~{scor_primul}% ocupat — {primul['status_locuri']}. Ajunge in ~{primul['eta_min']} min{extra_capat}."
            )
        else:
            decizie = "NICIUN BUS PE SENS"
            motiv = f"Nu am detectat autobuze 36 care sa mai ajunga la {statie} pe sensul {sens_label} (total active pe linie: {total_36_pe_traseu})."

        return {
            "ok": True,
            "linie": "36",
            "directie": directie,
            "sens_label": sens_label,
            "statie": statie,
            "statie_coords": {"lat": lat_s, "lon": lon_s},
            "data_locala": now.strftime("%Y-%m-%d"),
            "ora_locala": now.strftime("%H:%M:%S"),
            "este_weekend": este_weekend,
            "este_vacanta": este_vacanta,
            "nume_vacanta": nume_vacanta,
            "ploaie": ploaie_ef,
            "cursuri": cursuri_ef,
            "autobuze_active_36": len(lista_filtrata),
            "total_autobuze_linie": total_36_pe_traseu,
            "scor_aglomeratie": scor_primul,
            "scor_al_doilea": scor_al_doilea,
            "decizie": decizie,
            "motiv": motiv,
            "primul_autobuz": primul,
            "al_doilea_autobuz": al_doilea,
            "toate_autobuzele_36": lista_filtrata,
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}