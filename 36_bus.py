import csv
import io
import json
import math
import os
import re
import statistics
import time
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import requests
from fastapi import Body, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse

TZ = ZoneInfo("Europe/Bucharest")
TRANZY_BASE = "https://api.tranzy.ai/v1/opendata"
AGENCY_ID = "1"  # CTP Iași

ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "Florinbos2.")
LOGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "urcari_colectate.json")

ALLOWED_CROWD_CODES = {
    "scaune_libere": {
        "label": "Locuri libere",
        "score": 25,
        "aglomerat": False,
    },
    "scaune_ocupate": {
        "label": "Scaune ocupate",
        "score": 52,
        "aglomerat": False,
    },
    "in_picioare_spatiu": {
        "label": "În picioare",
        "score": 72,
        "aglomerat": True,
    },
    "inghesuit": {
        "label": "Aglomerat",
        "score": 93,
        "aglomerat": True,
    },
    "coborat": {
        "label": "Am coborât",
        "score": None,
        "aglomerat": False,
    },
}

ALLOWED_QUICK_TAGS = {
    "usa_lenta": "Ușă lentă",
    "clima": "Aer / căldură",
    "intarziat": "Întârziat",
}

app = FastAPI(title="CTP Iași Live API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

_CACHE: Dict[str, Tuple[float, Any]] = {}
_IP_BUCKETS: Dict[str, List[float]] = {}


def clean_line_name(raw_name: str, fallback_id: str) -> str:
    cleaned = re.sub(r"\s+", " ", str(raw_name or fallback_id)).strip()
    cleaned = re.sub(r"(?<=\d)\.$", "", cleaned).strip()
    return cleaned or fallback_id


def get_api_key() -> str:
    key = os.getenv("TRANZY_API_KEY", "").strip()
    if not key:
        raise RuntimeError("Lipsește TRANZY_API_KEY în variabilele de mediu.")
    return key


def tranzy_get(endpoint: str, ttl: int = 300) -> Any:
    now = time.time()
    if endpoint in _CACHE:
        ts, data = _CACHE[endpoint]
        if now - ts < ttl:
            return data

    headers = {
        "X-API-KEY": get_api_key(),
        "X-Agency-Id": AGENCY_ID,
        "Accept": "application/json",
    }
    resp = requests.get(f"{TRANZY_BASE}/{endpoint}", headers=headers, timeout=12)
    resp.raise_for_status()
    data = resp.json()
    _CACHE[endpoint] = (now, data)
    return data


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def parse_iso_ts(ts_str: Optional[str]) -> Optional[float]:
    if not ts_str:
        return None
    try:
        dt = datetime.fromisoformat(str(ts_str))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        return dt.timestamp()
    except Exception:
        return None


def build_lines_index() -> Dict[str, Any]:
    now = time.time()
    if "lines_index" in _CACHE and now - _CACHE["lines_index"][0] < 600:
        return _CACHE["lines_index"][1]

    routes = tranzy_get("routes", ttl=600)
    trips = tranzy_get("trips", ttl=600)
    stop_times = tranzy_get("stop_times", ttl=600)
    stops = tranzy_get("stops", ttl=600)

    stops_by_id = {str(s["stop_id"]): s for s in stops if s.get("stop_id") is not None}

    st_by_trip: Dict[str, List[Dict[str, Any]]] = {}
    for st in stop_times:
        tid = str(st.get("trip_id", ""))
        if tid:
            st_by_trip.setdefault(tid, []).append(st)

    for tid in st_by_trip:
        st_by_trip[tid].sort(key=lambda x: int(x.get("stop_sequence", 0)))

    trips_by_route: Dict[str, List[Dict[str, Any]]] = {}
    for t in trips:
        rid = str(t.get("route_id", ""))
        if rid:
            trips_by_route.setdefault(rid, []).append(t)

    linii_list = []
    by_route_id: Dict[str, Any] = {}
    seen_names = set()

    for r in routes:
        rid = str(r.get("route_id", ""))
        if not rid:
            continue
        short_name = clean_line_name(r.get("route_short_name") or "", rid)
        route_type = r.get("route_type")
        r_trips = trips_by_route.get(rid, [])
        if not r_trips:
            continue

        by_dir: Dict[str, List[Dict[str, Any]]] = {}
        for t in r_trips:
            d_raw = t.get("direction_id")
            d_key = f"dir_{d_raw if d_raw is not None else 0}"
            by_dir.setdefault(d_key, []).append(t)

        directions_out = []
        directions_map = {}

        for d_key in sorted(by_dir.keys()):
            d_trips = by_dir[d_key]
            trip_ids = {str(t["trip_id"]) for t in d_trips if t.get("trip_id") is not None}

            best_trip = max(d_trips, key=lambda t: len(st_by_trip.get(str(t.get("trip_id", "")), [])))
            best_tid = str(best_trip.get("trip_id", ""))
            seq = st_by_trip.get(best_tid, [])

            dir_stops = []
            for idx, item in enumerate(seq, start=1):
                sid = str(item.get("stop_id", ""))
                s_obj = stops_by_id.get(sid)
                if not s_obj:
                    continue
                lat = s_obj.get("stop_lat")
                lon = s_obj.get("stop_lon")
                if lat is None or lon is None:
                    continue
                dir_stops.append({
                    "id": sid,
                    "index": idx,
                    "nume": str(s_obj.get("stop_name") or f"Stația {idx}"),
                    "lat": float(lat),
                    "lon": float(lon),
                })

            if len(dir_stops) < 2:
                continue

            headsign = str(best_trip.get("trip_headsign") or "").strip()
            label = f"{dir_stops[0]['nume']} → {headsign or dir_stops[-1]['nume']}"

            dir_payload = {
                "key": d_key,
                "direction_id": best_trip.get("direction_id"),
                "label": label,
                "trip_ids": list(trip_ids),
                "stops": dir_stops,
            }
            directions_out.append({
                "key": d_key,
                "label": label,
                "stops": dir_stops,
            })
            directions_map[d_key] = dir_payload

        if not directions_out:
            continue

        dedup_key = f"{short_name.lower()}_{route_type}"
        if dedup_key in seen_names:
            continue
        seen_names.add(dedup_key)

        line_entry = {
            "route_id": rid,
            "short_name": short_name,
            "long_name": str(r.get("route_long_name") or ""),
            "route_type": route_type,
            "directions": directions_out,
        }
        linii_list.append(line_entry)
        by_route_id[rid] = {
            **line_entry,
            "directions_map": directions_map,
        }

    def sort_key(item: Dict[str, Any]):
        sn = item["short_name"]
        m = re.match(r"^(\d+)([a-zA-Z]*)$", sn)
        if m:
            return (0, int(m.group(1)), m.group(2).lower())
        return (1, 9999, sn.lower())

    linii_list.sort(key=sort_key)
    result = {"linii": linii_list, "by_route_id": by_route_id}
    _CACHE["lines_index"] = (now, result)
    return result


def vehicle_matches_route_and_type(v: Dict[str, Any], route_id: str, route_type: Any) -> bool:
    v_rid = v.get("route_id")
    if v_rid is None or str(v_rid) != str(route_id):
        return False

    v_type = v.get("vehicle_type")
    if route_type is not None and v_type is not None:
        try:
            if int(v_type) != int(route_type):
                return False
        except (ValueError, TypeError):
            pass
    return True


def closest_stop_index(lat: float, lon: float, stops: List[Dict[str, Any]]) -> Tuple[int, float]:
    best_i = 0
    best_d = float("inf")
    for i, s in enumerate(stops):
        d = haversine_km(lat, lon, s["lat"], s["lon"])
        if d < best_d:
            best_d = d
            best_i = i
    return best_i, best_d


def vehicle_matches_direction(
    v: Dict[str, Any],
    dir_info: Dict[str, Any],
    all_dirs_map: Dict[str, Any],
) -> bool:
    valid_trip_ids = set(dir_info.get("trip_ids") or [])
    v_tid = v.get("trip_id")

    if v_tid is not None and str(v_tid).strip() != "":
        v_tid_str = str(v_tid)
        if v_tid_str in valid_trip_ids:
            return True
        for other_key, other_dir in all_dirs_map.items():
            if other_key != dir_info["key"] and v_tid_str in set(other_dir.get("trip_ids") or []):
                return False

    stops = dir_info.get("stops") or []
    if len(stops) < 2:
        return False
    v_lat, v_lon = float(v["latitude"]), float(v["longitude"])
    idx, dist_km = closest_stop_index(v_lat, v_lon, stops)
    if dist_km > 0.65:
        return False

    if idx == len(stops) - 1 and dist_km < 0.12:
        return False

    return True


def classify_vehicle(v: Dict[str, Any], route_type: Any) -> Dict[str, Any]:
    label = str(v.get("label") or v.get("id") or "")
    v_type = v.get("vehicle_type") if v.get("vehicle_type") is not None else route_type
    is_tram = str(v_type) == "0"

    if is_tram:
        return {
            "model": "Tramvai CTP Iași",
            "categorie": "TRAMVAI",
            "capacitate_totala": 160,
            "locuri_scaune": 36,
        }

    if label.startswith(("1", "2")) and len(label) == 3:
        return {
            "model": "Autobuz scurt",
            "categorie": "MIC",
            "capacitate_totala": 55,
            "locuri_scaune": 18,
        }
    return {
        "model": "Autobuz CTP Iași",
        "categorie": "STANDARD",
        "capacitate_totala": 90,
        "locuri_scaune": 28,
    }


def load_collected_logs() -> List[Dict[str, Any]]:
    if not os.path.exists(LOGS_FILE):
        return []
    try:
        with open(LOGS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def save_collected_logs(items: List[Dict[str, Any]]) -> None:
    with open(LOGS_FILE, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)


def aggregate_live_reports(linie: str, bus_nr: str, logs: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    now_ts = time.time()
    by_device: Dict[str, Dict[str, Any]] = {}

    for item in logs:
        if item.get("eveniment") == "coborare":
            continue
        if str(item.get("linie") or "") != str(linie):
            continue
        if bus_nr and item.get("bus_nr") and str(item.get("bus_nr")) != str(bus_nr):
            continue

        ts = parse_iso_ts(item.get("primit_la"))
        if ts is None or (now_ts - ts) > 1200:
            continue

        code = str(item.get("aglomerat_code") or "")
        meta = ALLOWED_CROWD_CODES.get(code)
        if not meta or meta["score"] is None:
            continue

        dev = str(item.get("device_id") or item.get("id") or "")
        by_device[dev] = {
            "score": int(meta["score"]),
            "weight": 2 if item.get("gps_verificat") else 1,
            "ts": ts,
        }

    if not by_device:
        return None

    entries = list(by_device.values())
    raw_scores = [e["score"] for e in entries]
    med_raw = statistics.median(raw_scores)

    if len(entries) >= 3:
        filtered = [e for e in entries if abs(e["score"] - med_raw) <= 45]
        if len(filtered) >= 2:
            entries = filtered

    weighted: List[int] = []
    for e in entries:
        weighted.extend([e["score"]] * e["weight"])

    med_score = int(round(statistics.median(weighted)))
    if med_score >= 82:
        label = "Aglomerat"
    elif med_score >= 62:
        label = "În picioare"
    elif med_score >= 42:
        label = "Scaune ocupate"
    else:
        label = "Liber"

    cnt = len(by_device)
    sursa_txt = "Din 1 raport recent" if cnt == 1 else f"Din {cnt} rapoarte recente"
    return {
        "score": med_score,
        "status": label,
        "raportari_independente": cnt,
        "sursa": sursa_txt,
    }


def estimate_occupancy(
    now_dt: datetime,
    ploaie: bool,
    cursuri: bool,
    progress_ratio: float,
    categorie: str,
) -> Tuple[int, str]:
    hour = now_dt.hour + now_dt.minute / 60.0
    is_weekend = now_dt.weekday() >= 5

    base = 32
    if not is_weekend:
        if 7.2 <= hour <= 9.2:
            base = 66 if cursuri else 50
        elif 12.0 <= hour <= 14.5:
            base = 58 if cursuri else 44
        elif 15.8 <= hour <= 18.2:
            base = 64 if cursuri else 52
        elif hour >= 21.0 or hour < 6.0:
            base = 18
    else:
        base = 28

    if ploaie:
        base += 14
    if categorie == "MIC":
        base += 12
    elif categorie == "TRAMVAI":
        base -= 8

    mid_factor = math.sin(max(0.0, min(1.0, progress_ratio)) * math.pi)
    score = int(round(max(10, min(97, base + mid_factor * 16))))

    if score >= 82:
        status = "Aglomerat"
    elif score >= 62:
        status = "În picioare"
    elif score >= 42:
        status = "Scaune ocupate"
    else:
        status = "Liber"

    return score, status


def is_university_session(d: date) -> Tuple[bool, bool, Optional[str]]:
    if (d.month == 12 and d.day >= 21) or (d.month == 1 and d.day <= 7):
        return False, True, "Vacanță de iarnă"
    if d.month in (7, 8, 9):
        return False, True, "Vacanță de vară"
    if d.weekday() >= 5:
        return False, False, None
    return True, False, None


def verify_admin(token: Optional[str], auth_header: Optional[str]) -> None:
    bearer = ""
    if auth_header and auth_header.lower().startswith("bearer "):
        bearer = auth_header[7:].strip()
    provided = (token or bearer).strip()
    if not ADMIN_TOKEN or provided != ADMIN_TOKEN:
        raise HTTPException(status_code=401, detail="Acces permis doar administratorului.")


def check_ip_rate_limit(client_ip: str) -> None:
    now = time.time()
    window = _IP_BUCKETS.get(client_ip, [])
    window = [t for t in window if now - t < 600]
    if len(window) >= 16:
        raise HTTPException(status_code=429, detail="Prea multe cereri de pe această conexiune.")
    window.append(now)
    _IP_BUCKETS[client_ip] = window


def evaluate_vehicle_proximity(
    route_id: str,
    user_lat: Optional[float],
    user_lon: Optional[float],
    requested_bus_nr: str,
) -> Dict[str, Any]:
    if user_lat is None or user_lon is None:
        return {
            "gps_verificat": False,
            "distanta_vehicul_m": None,
            "detected_bus_nr": requested_bus_nr,
            "pondere": 0.25,
        }

    try:
        vehicles_raw = tranzy_get("vehicles", ttl=10)
    except Exception:
        return {
            "gps_verificat": False,
            "distanta_vehicul_m": None,
            "detected_bus_nr": requested_bus_nr,
            "pondere": 0.35,
        }

    best_dist_m: Optional[int] = None
    best_label = requested_bus_nr

    for v in vehicles_raw:
        if str(v.get("route_id") or "") != str(route_id):
            continue
        v_lat = v.get("latitude")
        v_lon = v.get("longitude")
        if v_lat is None or v_lon is None:
            continue
        dist_m = int(round(haversine_km(float(user_lat), float(user_lon), float(v_lat), float(v_lon)) * 1000))
        if best_dist_m is None or dist_m < best_dist_m:
            best_dist_m = dist_m
            best_label = str(v.get("label") or v.get("id") or requested_bus_nr)

    verified = best_dist_m is not None and best_dist_m <= 120
    final_bus = requested_bus_nr or (best_label if verified else "")
    return {
        "gps_verificat": verified,
        "distanta_vehicul_m": best_dist_m,
        "detected_bus_nr": final_bus,
        "pondere": 1.0 if verified else 0.25,
    }


@app.get("/")
def serve_index():
    return FileResponse("index.html")


@app.get("/api/iasi/linii")
def api_linii():
    try:
        idx = build_lines_index()
        return {"ok": True, "linii": idx["linii"]}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.get("/api/iasi/status")
def api_status(
    route_id: str = Query(...),
    directie: str = Query("dir_0"),
    statie: str = Query(""),
    ploaie: Optional[bool] = Query(None),
    cursuri: Optional[bool] = Query(None),
):
    try:
        idx = build_lines_index()
        line_data = idx["by_route_id"].get(str(route_id))
        if not line_data:
            return {"ok": False, "error": f"Linia {route_id} nu a fost găsită."}

        dirs_map = line_data["directions_map"]
        dir_info = dirs_map.get(directie) or next(iter(dirs_map.values()))
        stops = dir_info["stops"]

        target_idx = 0
        for i, s in enumerate(stops):
            if s["id"] == str(statie) or s["nume"].lower() == str(statie).lower():
                target_idx = i
                break
        target_stop = stops[target_idx]

        now_dt = datetime.now(TZ)
        auto_cursuri, este_vacanta, _ = is_university_session(now_dt.date())
        final_cursuri = auto_cursuri if cursuri is None else bool(cursuri)
        final_ploaie = False if ploaie is None else bool(ploaie)

        vehicles_raw = tranzy_get("vehicles", ttl=10)
        collected_logs = load_collected_logs()

        dir_vehicles: List[Dict[str, Any]] = []
        for v in vehicles_raw:
            if v.get("latitude") is None or v.get("longitude") is None:
                continue
            if not vehicle_matches_route_and_type(v, route_id, line_data.get("route_type")):
                continue
            if not vehicle_matches_direction(v, dir_info, dirs_map):
                continue
            dir_vehicles.append(v)

        approaching: List[Dict[str, Any]] = []
        on_direction_all: List[Dict[str, Any]] = []

        for v in dir_vehicles:
            v_lat = float(v["latitude"])
            v_lon = float(v["longitude"])
            v_stop_idx, snap_dist = closest_stop_index(v_lat, v_lon, stops)

            dist_to_target_km = haversine_km(v_lat, v_lon, target_stop["lat"], target_stop["lon"])
            dist_to_target_m = int(round(dist_to_target_km * 1000))

            # Un vehicul foarte aproape (<= 140m) de stația țintă nu este „trecut”
            has_passed_target = False
            if dist_to_target_m > 140 and target_idx + 1 < len(stops):
                next_stop = stops[target_idx + 1]
                dist_to_next = haversine_km(v_lat, v_lon, next_stop["lat"], next_stop["lon"])
                seg_len = max(
                    0.06,
                    haversine_km(target_stop["lat"], target_stop["lon"], next_stop["lat"], next_stop["lon"]),
                )
                if v_stop_idx > target_idx or (
                    dist_to_next < dist_to_target_km and dist_to_target_km > 0.14 and dist_to_next < seg_len * 0.75
                ):
                    has_passed_target = True

            if dist_to_target_m <= 140 and not has_passed_target:
                dist_along = dist_to_target_km
                eta_min = 0
                sosește_acum = True
            elif not has_passed_target and v_stop_idx <= target_idx:
                dist_along = haversine_km(v_lat, v_lon, stops[v_stop_idx]["lat"], stops[v_stop_idx]["lon"])
                for k in range(v_stop_idx, target_idx):
                    dist_along += haversine_km(
                        stops[k]["lat"], stops[k]["lon"],
                        stops[k + 1]["lat"], stops[k + 1]["lon"],
                    )
                speed_kmh = float(v.get("speed") or 0)
                avg_speed = speed_kmh if 10.0 <= speed_kmh <= 45.0 else 19.0
                eta_min = max(1, int(round((dist_along / avg_speed) * 60 + 0.5)))
                sosește_acum = False
            else:
                dist_along = dist_to_target_km
                speed_kmh = float(v.get("speed") or 0)
                avg_speed = speed_kmh if 10.0 <= speed_kmh <= 45.0 else 19.0
                eta_min = max(1, int(round((dist_along / avg_speed) * 60 + 0.5)))
                sosește_acum = False

            meta = classify_vehicle(v, line_data.get("route_type"))
            prog = v_stop_idx / max(1, len(stops) - 1)
            occ_pct, status_locuri = estimate_occupancy(
                now_dt, final_ploaie, final_cursuri, prog, meta["categorie"]
            )

            bus_label = str(v.get("label") or v.get("id") or "")
            sursa_estimare = "Estimare din orar"
            din_rapoarte = False
            raportari_live = 0

            live_agg = aggregate_live_reports(line_data["short_name"], bus_label, collected_logs)
            if live_agg:
                occ_pct = live_agg["score"]
                status_locuri = live_agg["status"]
                sursa_estimare = live_agg["sursa"]
                din_rapoarte = True
                raportari_live = live_agg["raportari_independente"]

            in_capat = v_stop_idx == 0 and snap_dist < 0.15
            bus_obj = {
                "id": str(v.get("id") or v.get("label") or ""),
                "label": bus_label,
                "lat": v_lat,
                "lon": v_lon,
                "speed": speed_kmh,
                "eta_min": eta_min,
                "soseste_acum": sosește_acum,
                "distanta_m": dist_to_target_m,
                "distanta_km": round(dist_along, 2),
                "grad_ocupare_procent": occ_pct,
                "status_locuri": status_locuri,
                "sursa_estimare": sursa_estimare,
                "din_rapoarte": din_rapoarte,
                "raportari_live": raportari_live,
                "in_capat_plecare": in_capat,
                "a_trecut_de_statie": has_passed_target,
                **meta,
            }

            on_direction_all.append(bus_obj)

            if not has_passed_target and (
                dist_to_target_m <= 140
                or v_stop_idx < target_idx
                or (v_stop_idx == target_idx and snap_dist < 0.15)
            ):
                approaching.append(bus_obj)

        approaching.sort(key=lambda x: (0 if x.get("soseste_acum") else 1, x["eta_min"], x["distanta_km"]))
        on_direction_all.sort(key=lambda x: (x["a_trecut_de_statie"], 0 if x.get("soseste_acum") else 1, x["eta_min"], x["distanta_km"]))

        b1 = approaching[0] if len(approaching) >= 1 else None
        b2 = approaching[1] if len(approaching) >= 2 else None

        decizie = "FARA_VEHICUL"
        scor = 0
        if b1:
            scor = b1["grad_ocupare_procent"]
            if scor >= 80 and b2 and (b2["eta_min"] - b1["eta_min"]) <= 12 and b2["grad_ocupare_procent"] <= scor - 15:
                decizie = "ASTEAPTA_URMATORUL"
            else:
                decizie = "URCA"

        return {
            "ok": True,
            "linie": line_data["short_name"],
            "route_type": line_data.get("route_type"),
            "route_id": str(route_id),
            "directie": dir_info["key"],
            "statie": target_stop["nume"],
            "ora_locala": now_dt.strftime("%H:%M:%S"),
            "este_weekend": now_dt.weekday() >= 5,
            "este_vacanta": este_vacanta,
            "cursuri": final_cursuri,
            "ploaie": final_ploaie,
            "decizie": decizie,
            "scor_aglomeratie": scor,
            "din_rapoarte": bool(b1 and b1["din_rapoarte"]),
            "sursa_estimare": b1["sursa_estimare"] if b1 else "Estimare din orar",
            "primul_autobuz": b1,
            "al_doilea_autobuz": b2,
            "toate_autobuzele_traseu": on_direction_all,
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/iasi/urcari")
def post_urcare(request: Request, payload: Dict[str, Any] = Body(...)):
    client_ip = request.client.host if request.client else "unknown"
    check_ip_rate_limit(client_ip)

    linie = str(payload.get("linie") or "").strip()[:16]
    route_id = str(payload.get("route_id") or "").strip()[:24]
    obs_code = str(payload.get("aglomerat_code") or "").strip()
    eveniment = str(payload.get("eveniment") or "urcare").strip()
    device_id = str(payload.get("device_id") or "").strip()[:64]
    prezenta = "in_vehicul" if payload.get("prezenta") == "in_vehicul" else "din_statie"

    if not linie or obs_code not in ALLOWED_CROWD_CODES:
        raise HTTPException(status_code=400, detail="Alege unul dintre niveluri.")

    if eveniment == "urcare" and obs_code == "coborat":
        raise HTTPException(status_code=400, detail="Alege unul dintre niveluri.")

    logs = load_collected_logs()
    entry_id = str(payload.get("id") or f"{int(time.time() * 1000)}")[:64]
    existing_idx = next((i for i, item in enumerate(logs) if str(item.get("id")) == entry_id), None)

    now_dt = datetime.now(TZ)
    now_ts = now_dt.timestamp()
    today_str = now_dt.strftime("%Y-%m-%d")

    is_correction = existing_idx is not None and str(logs[existing_idx].get("device_id") or "") == device_id

    if device_id and eveniment == "urcare" and not is_correction:
        daily_count = 0
        for item in reversed(logs):
            if str(item.get("device_id") or "") != device_id:
                continue
            if item.get("data") == today_str:
                daily_count += 1
            if str(item.get("linie") or "") == linie and item.get("eveniment") == "urcare":
                prev_ts = parse_iso_ts(item.get("primit_la"))
                if prev_ts is not None and (now_ts - prev_ts) < 420:
                    raise HTTPException(
                        status_code=429,
                        detail="Ai trimis deja un raport recent pe această linie.",
                    )
        if daily_count >= 30:
            raise HTTPException(status_code=429, detail="Ai atins limita zilnică.")

    raw_lat = payload.get("user_lat")
    raw_lon = payload.get("user_lon")
    try:
        user_lat = float(raw_lat) if raw_lat is not None else None
        user_lon = float(raw_lon) if raw_lon is not None else None
    except (TypeError, ValueError):
        user_lat, user_lon = None, None

    requested_bus = str(payload.get("bus_nr") or "").strip()[:24]
    prox = evaluate_vehicle_proximity(route_id, user_lat, user_lon, requested_bus)

    raw_tags = payload.get("etichete_rapide")
    clean_tags: List[str] = []
    if isinstance(raw_tags, list):
        for t in raw_tags[:4]:
            key = str(t or "").strip()
            if key in ALLOWED_QUICK_TAGS:
                clean_tags.append(ALLOWED_QUICK_TAGS[key])

    code_meta = ALLOWED_CROWD_CODES[obs_code]
    moved_with_vehicle = bool(payload.get("miscat_cu_vehiculul"))

    pondere = prox["pondere"]
    if prezenta == "in_vehicul" and prox["gps_verificat"] and moved_with_vehicle:
        pondere = 1.25
    elif prezenta == "din_statie":
        pondere = min(pondere, 0.5)

    entry = {
        "id": entry_id,
        "device_id": device_id or "anon",
        "eveniment": "coborare" if eveniment == "coborare" else "urcare",
        "prezenta": prezenta,
        "cursa_id": str(payload.get("cursa_id") or "")[:48] or None,
        "primit_la": now_dt.isoformat(),
        "data": today_str,
        "ora": now_dt.strftime("%H:%M:%S"),
        "zi_saptamana": str(payload.get("zi_saptamana") or "")[:12],
        "linie": linie,
        "statie": str(payload.get("statie") or "")[:80],
        "sens_label": str(payload.get("sens_label") or "")[:120],
        "ploaie": bool(payload.get("ploaie")),
        "cursuri": bool(payload.get("cursuri")),
        "este_weekend": bool(payload.get("este_weekend")),
        "este_vacanta": bool(payload.get("este_vacanta")),
        "aglomerat": code_meta["aglomerat"],
        "aglomerat_code": obs_code,
        "aglomerat_label": code_meta["label"],
        "bus_nr": prox["detected_bus_nr"],
        "estimare_model_procent": payload.get("estimare_model_procent"),
        "gps_verificat": prox["gps_verificat"],
        "distanta_vehicul_m": prox["distanta_vehicul_m"],
        "miscat_cu_vehiculul": moved_with_vehicle,
        "pondere": pondere,
        "etichete_rapide": clean_tags,
        "nota": str(payload.get("nota") or "").strip()[:120],
    }

    if is_correction and existing_idx is not None:
        logs[existing_idx] = entry
    else:
        logs.append(entry)

    save_collected_logs(logs)
    return {
        "ok": True,
        "id": entry["id"],
        "gps_verificat": entry["gps_verificat"],
        "bus_nr": entry["bus_nr"],
        "total": len(logs),
    }


@app.delete("/api/iasi/urcari/{entry_id}")
def delete_urcare(entry_id: str, device_id: str = Query("")):
    logs = load_collected_logs()
    new_logs = [
        item for item in logs
        if not (str(item.get("id")) == str(entry_id) and (not device_id or str(item.get("device_id")) == device_id))
    ]
    if len(new_logs) != len(logs):
        save_collected_logs(new_logs)
    return {"ok": True}


@app.get("/api/iasi/urcari")
def get_urcari(
    token: Optional[str] = Query(None),
    authorization: Optional[str] = Header(None),
):
    verify_admin(token, authorization)
    logs = load_collected_logs()
    return {"ok": True, "total": len(logs), "urcari": logs}


@app.get("/api/iasi/urcari.csv")
def get_urcari_csv(
    token: Optional[str] = Query(None),
    authorization: Optional[str] = Header(None),
):
    verify_admin(token, authorization)
    logs = load_collected_logs()
    cols = [
        "id", "device_id", "eveniment", "prezenta", "cursa_id", "primit_la", "data",
        "ora", "zi_saptamana", "linie", "statie", "sens_label", "ploaie", "cursuri",
        "este_weekend", "este_vacanta", "aglomerat", "aglomerat_code",
        "aglomerat_label", "bus_nr", "estimare_model_procent",
        "gps_verificat", "distanta_vehicul_m", "miscat_cu_vehiculul", "pondere",
        "etichete_rapide", "nota",
    ]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    writer.writeheader()
    for row in logs:
        out_row = dict(row)
        if isinstance(out_row.get("etichete_rapide"), list):
            out_row["etichete_rapide"] = ", ".join(out_row["etichete_rapide"])
        writer.writerow(out_row)
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="urcari_colectate_iasi.csv"'},
    )
