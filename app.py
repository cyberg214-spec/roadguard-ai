"""ROADGUARD AI — Google Maps-style dark Command Center.

- Full-viewport Leaflet satellite map (no main-page scrollbar)
- Floating top-right Account avatar button
- Floating bottom-left ☰ Menu
- Search pill, severity chips, GPS crosshair, route button
- Demo images for external dataset records without photos
"""
import base64
import html
import json
import math
import mimetypes
import re
import asyncio
import sys
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import streamlit.components.v1 as components
import threading
import time

from camera_engine import GPSState, RoadGuardEngine, IPCameraWorker, make_webrtc_processor


def silence_winerror_10054(loop, context):
    exc = context.get("exception")
    if isinstance(exc, ConnectionResetError) and getattr(exc, "winerror", None) == 10054:
        return
    loop.default_exception_handler(context)

if sys.platform.startswith("win"):
    try:
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(silence_winerror_10054)
    except RuntimeError:
        pass

st.set_page_config(page_title="ROADGUARD AI", page_icon="🚧", layout="wide",
                   initial_sidebar_state="collapsed")

# ---------------- PATHS ----------------
BASE_DIR = Path(__file__).resolve().parent
OUTPUTS_DIR = BASE_DIR / "outputs"
RECORDINGS_DIR = OUTPUTS_DIR / "recordings"
EVIDENCE_DIR = OUTPUTS_DIR / "evidence"
DEMO_IMAGES_DIR = BASE_DIR / "data" / "demo_images"
SHARED_FILE = OUTPUTS_DIR / "shared_hazards.json"
USERS_FILE = BASE_DIR / "users.json"
PROFILES_FILE = BASE_DIR / "profiles.json"
PROFILE_PIC_DIR = BASE_DIR / "assets" / "profiles"
PROFILE_PIC_DIR.mkdir(parents=True, exist_ok=True)

# ---------------- AUTH ----------------
DEFAULT_USERS = {
    "driver1": {"password": "road123", "role": "driver", "display_name": "Driver 1"},
    "admin": {"password": "admin123", "role": "admin", "display_name": "Road Authority Admin"},
}

def load_users():
    users = {k: dict(v) for k, v in DEFAULT_USERS.items()}
    if USERS_FILE.exists():
        try:
            file_users = json.loads(USERS_FILE.read_text(encoding="utf-8-sig"))
            if isinstance(file_users, dict):
                for k, v in file_users.items():
                    if isinstance(v, dict):
                        users.setdefault(k, {}).update(v)
        except Exception:
            pass
    return users

def get_evidence_image_data(raw_path):
    try:
        if raw_path is None or pd.isna(raw_path):
            return ""
        raw_path = str(raw_path).strip()
        if not raw_path:
            return ""
        image_path = Path(raw_path)
        if not image_path.is_absolute():
            image_path = BASE_DIR / image_path
        image_path = image_path.resolve()
        evidence_root = EVIDENCE_DIR.resolve()
        image_path.relative_to(evidence_root)
        if not image_path.is_file():
            return ""
        if image_path.stat().st_size > 2 * 1024 * 1024:
            return ""
        mime_type = mimetypes.guess_type(str(image_path))[0] or "image/jpeg"
        if mime_type not in ("image/jpeg", "image/png", "image/webp"):
            return ""
        image_bytes = image_path.read_bytes()
        encoded = base64.b64encode(image_bytes).decode("ascii")
        return f"data:{mime_type};base64,{encoded}"
    except Exception:
        return ""

def get_demo_image_data(hazard_id):
    try:
        demo_images = sorted(DEMO_IMAGES_DIR.glob("*"), key=lambda p: p.name.lower())
        demo_images = [p for p in demo_images if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")]
        if not demo_images:
            return ""
        index = sum(ord(char) for char in str(hazard_id)) % len(demo_images)
        image_path = demo_images[index]
        mime_type = mimetypes.guess_type(str(image_path))[0] or "image/jpeg"
        encoded = base64.b64encode(image_path.read_bytes()).decode("ascii")
        return f"data:{mime_type};base64,{encoded}"
    except Exception as exc:
        print("Demo image error:", exc)
        return ""

def save_users(users):
    USERS_FILE.write_text(json.dumps(users, indent=2), encoding="utf-8")

def load_profiles():
    if PROFILES_FILE.exists():
        try:
            return json.loads(PROFILES_FILE.read_text(encoding="utf-8-sig"))
        except Exception:
            return {}
    return {}

def save_profiles(profiles):
    PROFILES_FILE.write_text(json.dumps(profiles, indent=2), encoding="utf-8")

def get_profile(username):
    return load_profiles().get(username, {})

def update_profile(username, display_name=None, pic_path=None, password=None):
    profiles = load_profiles()
    prof = profiles.get(username, {})
    if display_name:
        prof["display_name"] = display_name
    if pic_path:
        prof["pic"] = pic_path
    if password:
        prof["password"] = password
    profiles[username] = prof
    save_profiles(profiles)
    users = load_users()
    if username in users:
        if display_name:
            users[username]["display_name"] = display_name
        if password:
            users[username]["password"] = password
        save_users(users)
    return prof

def login_screen():
    st.markdown("## 🚧 ROADGUARD AI — Login")
    st.caption("Sign in to access the Smart Road Damage Command Center")
    with st.form("login_form"):
        username = st.text_input("Username")
        password = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Login")
        if submitted:
            users = load_users()
            user = users.get(username.strip())
            if user and user.get("password") == password:
                prof = get_profile(username.strip())
                st.session_state["user"] = {
                    "username": username.strip(),
                    "role": user.get("role", "driver"),
                    "display_name": prof.get("display_name", user.get("display_name", username)),
                    "pic": prof.get("pic"),
                }
                st.rerun()
            else:
                st.error("Invalid username or password.")
    st.info("Demo accounts:  `driver1 / road123`  •  `admin / admin123`")

if "user" not in st.session_state:
    login_screen()
    st.stop()

user = st.session_state["user"]

# ---------------- CONSTANTS ----------------
color_map = {"CRITICAL": "#ff3b3b", "HIGH": "#ff8c00", "MEDIUM": "#ffd700",
             "LOW": "#00cc66", "UNKNOWN": "#8b949e"}
BADGE = {"CRITICAL": "🔴", "HIGH": "🟠", "MEDIUM": "🟡", "LOW": "🟢", "UNKNOWN": "⚪"}
ORDER = list(color_map)
ACTIONS = {"CRITICAL": "Immediate repair: high risk to vehicles",
           "HIGH": "Repair within 48 hours",
           "MEDIUM": "Schedule for next maintenance cycle"}

# ---------------- GLOBAL STYLES ----------------
st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Barlow:wght@400;500;600;700&display=swap');
.stApp {background:#0E1117; color:#E6EDF3;}
.stApp, .stApp p, .stApp label, .stApp h1, .stApp h2, .stApp h3 {font-family:'Barlow',sans-serif;}
html, body, .stApp {min-height:100vh !important; overflow-x:hidden !important; overflow-y:auto !important;}
[data-testid="stAppViewContainer"],
[data-testid="stMain"],
[data-testid="stMainBlockContainer"],
.block-container {
    min-height:100vh !important;
    padding:0 !important;
    margin:0 !important;
    max-width:100% !important;
    overflow:visible !important;
}
iframe {overflow:hidden !important; border:none !important; display:block !important; margin:0 !important; padding:0 !important;}
iframe[title="streamlit.components.v1.components.html"] {height:100vh !important; width:100% !important;}
#MainMenu, footer, [data-testid="stDecoration"], [data-testid="stToolbarActions"],
[data-testid="stAppDeployButton"], [data-testid="stMainMenu"] {display:none !important;}
header[data-testid="stHeader"] {display:none !important; height:0 !important;}
[data-testid="stSidebar"], [data-testid="collapsedControl"] {display:none !important;}
.st-key-rg-account-panel-v2 {position:fixed !important; top:14px !important; right:18px !important; z-index:99999 !important; width:auto !important;}
.st-key-rg-account-panel-v2 [data-testid="stPopover"] > button {
    width:54px !important; height:54px !important; min-width:54px !important; border-radius:50% !important;
    background:var(--avatar-url) center/cover no-repeat !important; border:2px solid #ffffff !important;
    box-shadow:0 3px 14px rgba(0,0,0,.35) !important; color:transparent !important; font-size:0 !important;
    padding:0 !important; overflow:hidden !important; cursor:pointer !important;
}
.st-key-rg-account-panel-v2 [data-testid="stPopover"] > button > div,
.st-key-rg-account-panel-v2 [data-testid="stPopover"] > button > span {background:transparent !important; color:transparent !important;}
.st-key-rg-account-panel-v2 [data-testid="stPopoverBody"] {min-width:320px !important; border-radius:16px !important; box-shadow:0 8px 30px rgba(0,0,0,.25) !important; z-index:100000 !important;}
.st-key-floating-menu {position:fixed !important; left:18px !important; bottom:22px !important; z-index:3000 !important; width:auto !important;}
.st-key-floating-menu [data-testid="stPopover"] > button {
    height:48px !important; min-width:48px !important; padding:0 18px !important; border-radius:999px !important;
    background:#ffffff !important; color:#202124 !important; border:1px solid rgba(0,0,0,.12) !important;
    box-shadow:0 3px 14px rgba(0,0,0,.28) !important; font-weight:600 !important;
}
.st-key-floating-menu [data-testid="stPopoverBody"] {min-width:280px !important; border-radius:16px !important; box-shadow:0 8px 30px rgba(0,0,0,.25) !important;}
</style>
""", unsafe_allow_html=True)

# ---------------- HELPERS ----------------
def haversine_m(lat1, lon1, lat2, lon2):
    R = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp/2)**2 + math.cos(p1)*math.cos(p2)*math.sin(dl/2)**2
    return 2 * R * math.asin(math.sqrt(a))

def alert(text, severity):
    st.markdown(f'<div class="alert" style="--c:{color_map.get(severity, "#8b949e")}">{text}</div>', unsafe_allow_html=True)

def badge(severity):
    return (f'<span class="badge" style="--c:{color_map.get(severity, "#8b949e")}">{html.escape(severity)}</span>')

def kpis(items):
    cards = "".join(f'<div class="kpi {cls}"><span>{label}</span><b>{value}</b></div>' for label, value, cls in items)
    st.markdown(f'<div class="kpis">{cards}</div>', unsafe_allow_html=True)

def dark(fig, height):
    fig.update_layout(height=height, margin=dict(l=0, r=0, t=0, b=0),
                      paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                      font=dict(color="#E6EDF3", family="Barlow"))
    return fig

def google_maps_figure(data, route_pts=None, car=None, dest=None, height=700, key="maps", zoom=16, center=None):
    fig = go.Figure()
    if route_pts:
        fig.add_trace(go.Scattermap(lat=[p[0] for p in route_pts], lon=[p[1] for p in route_pts],
                                    mode="lines", line=dict(width=6, color="#2f81f7"), name="Route", hoverinfo="skip"))
    if data is not None and len(data):
        sev = data["severity"].fillna("UNKNOWN").astype(str).str.upper().where(lambda s: s.isin(ORDER), "UNKNOWN")
        for level in ORDER:
            part = data[sev == level]
            if part.empty:
                continue
            fig.add_trace(go.Scattermap(lat=part["latitude"], lon=part["longitude"], mode="markers", hoverinfo="skip",
                                        marker=dict(size=34, color=color_map[level], opacity=0.22), showlegend=False))
            cols = [c for c in ("hazard_id", "damage_type", "confidence", "severity_score") if c in part]
            hover = ["<br>".join(f"{c}: {html.escape(str(r[c]))}" for c in cols) for _, r in part.iterrows()]
            fig.add_trace(go.Scattermap(lat=part["latitude"], lon=part["longitude"], mode="markers", name=level,
                                        marker=dict(size=14, color=color_map[level]), text=hover, hovertemplate="%{text}<extra></extra>"))
    if dest:
        fig.add_trace(go.Scattermap(lat=[dest[0]], lon=[dest[1]], mode="markers+text", name="Destination",
                                    marker=dict(size=22, color="#ff3b3b"), text=["🏁 Destination"], textposition="top center", textfont=dict(color="white")))
    if car is not None:
        fig.add_trace(go.Scattermap(lat=[car[0]], lon=[car[1]], mode="markers", marker=dict(size=44, color="rgba(66,133,244,0.22)"), hoverinfo="skip", showlegend=False))
        fig.add_trace(go.Scattermap(lat=[car[0]], lon=[car[1]], mode="markers", marker=dict(size=26, color="rgba(66,133,244,0.35)"), hoverinfo="skip", showlegend=False))
        fig.add_trace(go.Scattermap(lat=[car[0]], lon=[car[1]], mode="markers", marker=dict(size=20, color="#FFFFFF"), hoverinfo="skip", showlegend=False))
        fig.add_trace(go.Scattermap(lat=[car[0]], lon=[car[1]], mode="markers", name="Your location", marker=dict(size=14, color="#4285F4"), text=["You are here"], hovertemplate="%{text}<extra></extra>"))
    if center is None:
        center = ((data["latitude"].mean(), data["longitude"].mean()) if len(data) else (26.9124, 75.7873))
    fig.update_layout(
        map=dict(style="white-bg", zoom=zoom, center=dict(lat=center[0], lon=center[1]),
                 layers=[
                     {"sourcetype": "raster", "source": ["https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"], "below": "traces", "opacity": 1.0},
                     {"sourcetype": "raster", "source": ["https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Transportation/MapServer/tile/{z}/{y}/{x}"], "below": "traces", "opacity": 0.9},
                 ]),
        legend=dict(x=0.01, y=0.99, bgcolor="rgba(14,17,23,.8)"),
    )
    st.plotly_chart(dark(fig, height), width="stretch", key=key)


def render_leaflet_map(data, center=None, zoom=16, height=1000):
    records = []
    if data is not None and len(data):
        for _, row in data.iterrows():
            try:
                lat, lon = float(row.get("latitude")), float(row.get("longitude"))
                if not (math.isfinite(lat) and math.isfinite(lon)):
                    continue

                confidence = row.get("confidence", "")
                confidence = "" if pd.isna(confidence) else str(confidence)

                source = row.get("source", "Camera Detection")
                source = "Camera Detection" if pd.isna(source) else str(source)

                hazard_id = str(row.get("hazard_id", "Hazard"))

                # First use genuine camera evidence, if available.
                image_data = get_evidence_image_data(row.get("evidence_path", ""))
                image_label = "CAMERA EVIDENCE"

                # For external EDK records without photographs, use an illustrative demo image.
                if not image_data and "EDK Global Potholes Dataset" in source:
                    image_data = get_demo_image_data(hazard_id)
                    image_label = "DEMO IMAGE — ILLUSTRATIVE"

                records.append({
                    "lat": lat,
                    "lon": lon,
                    "id": hazard_id,
                    "type": str(row.get("damage_type", "Road damage")),
                    "severity": str(row.get("severity", "UNKNOWN")).upper(),
                    "confidence": confidence,
                    "score": str(row.get("severity_score", "")),
                    "image": image_data,
                    "image_label": image_label,
                    "timestamp": str(row.get("timestamp", "")),
                    "source": source,
                })
            except (TypeError, ValueError):
                continue

    center = center or (26.9124, 75.7873)
    payload = json.dumps(records, ensure_ascii=False).replace("</", "<\\/")
    center_json = json.dumps([float(center[0]), float(center[1])])

    page = r'''<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<style>
*{box-sizing:border-box}html,body{margin:0;padding:0;height:100vh;overflow:hidden;font-family:Arial, sans-serif;background:#e8eaed}
#map{height:100vh;width:100%;border-radius:0;overflow:hidden}
.leaflet-container{font:14px Arial,sans-serif}.leaflet-control-attribution{font-size:10px!important}
.topbar{position:absolute;z-index:1000;top:14px;left:14px;right:14px;display:flex;align-items:center;gap:10px;pointer-events:none}
.search-card{pointer-events:auto;background:#fff;color:#202124;border-radius:28px;box-shadow:0 2px 12px #0003;display:flex;align-items:center;gap:8px;padding:8px 14px;width:min(510px,calc(100% - 16px));min-height:52px}
.brand{font-weight:700;color:#1769aa;white-space:nowrap;font-size:14px}.search-card input{border:0;outline:0;font-size:15px;min-width:0;flex:1;color:#202124;background:transparent}
.round{border:0;background:#f1f3f4;color:#3c4043;width:36px;height:36px;border-radius:50%;cursor:pointer;font-size:17px;flex-shrink:0}
.chips{position:absolute;z-index:1000;top:78px;left:16px;display:flex;gap:8px;flex-wrap:wrap;max-width:calc(100% - 32px)}
.chip{border:0;border-radius:22px;background:#fff;color:#303134;padding:10px 14px;box-shadow:0 1px 6px #0002;cursor:pointer;font-size:13px;font-weight:600}
.chip.active{background:#e8f0fe;color:#1967d2}
.floating{position:absolute;z-index:1000;right:16px;display:flex;flex-direction:column;gap:8px}
.floating button{border:0;background:#fff;color:#3c4043;width:44px;height:44px;border-radius:50%;box-shadow:0 2px 8px #0003;cursor:pointer;font-size:19px}
#maptools{top:145px}#maptools button{font-size:18px}#gps{bottom:165px}
.info{position:absolute;z-index:1000;right:16px;bottom:18px;left:auto;background:#fff;color:#202124;border-radius:12px;padding:12px 15px;box-shadow:0 2px 12px #0003;max-width:min(390px,calc(100% - 32px));font-size:13px;line-height:1.45}
.info b{font-size:14px}.muted{color:#5f6368}.status{display:inline-block;width:8px;height:8px;border-radius:50%;background:#34a853;margin-right:6px}
.legend{display:flex;gap:10px;flex-wrap:wrap;margin-top:7px;color:#5f6368;font-size:11px}.legend i{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:4px}
.leaflet-popup-content-wrapper{border-radius:12px}.leaflet-popup-content{margin:12px 15px;line-height:1.5}
.hazard-dot{width:18px;height:18px;border-radius:50%;border:3px solid #fff;box-shadow:0 1px 6px #0008}
.user-dot{width:20px;height:20px;border-radius:50%;background:#4285f4;border:3px solid white;box-shadow:0 0 0 8px #4285f444,0 1px 6px #0005}
#message{font-size:11px;color:#5f6368;margin-top:4px}
@media(max-width:600px){.brand{display:none}.search-card{width:calc(100% - 58px)}.topbar{right:64px}.chips{top:76px}.chip{padding:8px 10px;font-size:12px}.info{bottom:12px;right:10px;max-width:calc(100% - 20px)}#gps{bottom:150px}}
</style></head><body>
<div id="map"></div>
<div class="topbar"><div class="search-card"><span style="font-size:19px">⌕</span><span class="brand">ROADGUARD</span><input id="query" placeholder="Search places, roads and addresses" autocomplete="off"><button class="round" id="search" title="Search">⌕</button><button class="round" id="route" title="Route from my location">➤</button></div></div>
<div class="chips"><button class="chip active" data-filter="ALL">🚧 All hazards</button><button class="chip" data-filter="CRITICAL">🔴 Critical</button><button class="chip" data-filter="HIGH">🟠 High risk</button><button class="chip" data-filter="MEDIUM">🟡 Medium</button><button class="chip" data-filter="LOW">🟢 Low</button></div>
<div class="floating" id="maptools"><button id="zoomIn" title="Zoom in">＋</button><button id="zoomOut" title="Zoom out">－</button><button id="layers" title="Switch map layer">▧</button></div>
<div class="floating" id="gps"><button id="locate" title="My location">◎</button></div>
<div class="info"><b>ROADGUARD AI · Live road map</b><div><span class="status"></span><span id="gpsStatus" class="muted">Waiting for location permission</span></div><div id="summary" class="muted">Loading road hazards…</div><div id="message"></div><div class="legend"><span><i style="background:#f44336"></i>Critical</span><span><i style="background:#ff9800"></i>High</span><span><i style="background:#fbc02d"></i>Medium</span><span><i style="background:#16a765"></i>Low</span></div></div>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<script>
const hazards=__HAZARDS__;
const start=__CENTER__;
const map=L.map('map',{zoomControl:false,preferCanvas:true}).setView(start,__ZOOM__);
const streets=L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',{maxZoom:20,attribution:'© OpenStreetMap contributors'});
const satellite=L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',{maxZoom:19,attribution:'Tiles © Esri'});
const labels=L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Transportation/MapServer/tile/{z}/{y}/{x}',{maxZoom:19,opacity:.95,attribution:'Esri'});
let isSatellite=true;satellite.addTo(map);labels.addTo(map);
const colors={CRITICAL:'#f44336',HIGH:'#ff9800',MEDIUM:'#fbc02d',LOW:'#16a765',UNKNOWN:'#78909c'};
let hazardLayer=L.layerGroup().addTo(map), userMarker=null, accuracyCircle=null, routeLayer=null, destinationMarker=null, userPosition=null, activeFilter='ALL';
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}

function drawHazards(){
  hazardLayer.clearLayers();
  let visible=hazards.filter(h=>activeFilter==='ALL'||h.severity===activeFilter);
  visible.forEach(h=>{
    let color=colors[h.severity]||colors.UNKNOWN;
    let icon=L.divIcon({className:'',html:`<div class="hazard-dot" style="background:${color}"></div>`,iconSize:[18,18],iconAnchor:[9,9]});
    let marker=L.marker([h.lat,h.lon],{icon}).addTo(hazardLayer);

    let noImageMsg = (h.source === "EDK Global Potholes Dataset")
      ? "External dataset record — original photograph not supplied."
      : "No camera evidence photograph available.";

    let evidenceHtml = h.image
      ? `<div style="margin-top:12px;">
           <div style="font-size:11px;color:#94a3b8;margin-bottom:6px;">${esc(h.image_label || 'ROAD IMAGE')}</div>
           <img src="${esc(h.image)}" alt="Road damage evidence"
                style="display:block;width:100%;max-width:320px;max-height:220px;object-fit:contain;border-radius:10px;background:#111827;border:1px solid #334155;" />
         </div>`
      : `<div style="margin-top:10px;color:#94a3b8;font-size:12px;">${noImageMsg}</div>`;

    let tsHtml = h.timestamp ? `<div style="font-size:11px;color:#94a3b8;margin-top:5px;">${esc(h.timestamp)}</div>` : '';

    marker.bindPopup(`
      <div style="width:300px;max-width:100%;font-family:Arial,sans-serif;">
        <div style="font-size:15px;font-weight:700;margin-bottom:6px;">${esc(h.id)}</div>
        <div style="font-size:13px;margin-bottom:6px;">${esc(h.type)}</div>
        <div style="font-weight:700;color:${color};margin-bottom:6px;">${esc(h.severity)}</div>
        <div style="font-size:12px;color:#64748b;">Confidence: ${esc(h.confidence || 'N/A')}</div>
        <div style="font-size:12px;color:#64748b;margin-top:4px;">
          Latitude: ${Number(h.lat).toFixed(6)}<br>
          Longitude: ${Number(h.lon).toFixed(6)}
        </div>
        ${tsHtml}
        ${evidenceHtml}
      </div>
    `);
  });
  document.getElementById('summary').textContent=`${visible.length} hazards shown · ${hazards.length} total detections`;
}
drawHazards();

function setMessage(t){document.getElementById('message').textContent=t||'';}
function updateGpsStatus(t){document.getElementById('gpsStatus').textContent=t;}
function updateUser(pos){userPosition=[pos.coords.latitude,pos.coords.longitude];let accuracy=pos.coords.accuracy||30;if(!userMarker){let icon=L.divIcon({className:'',html:'<div class="user-dot"></div>',iconSize:[20,20],iconAnchor:[10,10]});userMarker=L.marker(userPosition,{icon,zIndexOffset:1000}).addTo(map).bindPopup('You are here');accuracyCircle=L.circle(userPosition,{radius:accuracy,color:'#4285f4',weight:1,fillColor:'#4285f4',fillOpacity:.10}).addTo(map);}else{userMarker.setLatLng(userPosition);accuracyCircle.setLatLng(userPosition).setRadius(accuracy);}updateGpsStatus(`Live GPS · ±${Math.round(accuracy)} m accuracy`);}
function gpsError(err){updateGpsStatus(err.code===1?'Location permission denied': 'GPS unavailable');setMessage('Allow location access in your browser and press the location button again.');}
function locate(){if(!navigator.geolocation){gpsError({code:2});return;}updateGpsStatus('Requesting device location…');navigator.geolocation.getCurrentPosition(p=>{updateUser(p);map.flyTo(userPosition,17,{duration:1.1});setMessage('Map centered on your current position.');},gpsError,{enableHighAccuracy:true,timeout:15000,maximumAge:5000});if(window._rgWatch===undefined){window._rgWatch=navigator.geolocation.watchPosition(p=>updateUser(p),()=>{}, {enableHighAccuracy:true,maximumAge:3000,timeout:20000});}}
document.getElementById('locate').onclick=locate;
document.getElementById('zoomIn').onclick=()=>map.zoomIn();document.getElementById('zoomOut').onclick=()=>map.zoomOut();
document.getElementById('layers').onclick=()=>{if(isSatellite){map.removeLayer(satellite);map.removeLayer(labels);streets.addTo(map);isSatellite=false;setMessage('Street map enabled.');}else{map.removeLayer(streets);satellite.addTo(map);labels.addTo(map);isSatellite=true;setMessage('Satellite imagery enabled.');}};
document.querySelectorAll('.chip').forEach(b=>b.onclick=()=>{document.querySelectorAll('.chip').forEach(x=>x.classList.remove('active'));b.classList.add('active');activeFilter=b.dataset.filter;drawHazards();});
async function geocode(q){let url='https://nominatim.openstreetmap.org/search?format=json&limit=1&q='+encodeURIComponent(q);let r=await fetch(url,{headers:{'Accept-Language':'en'}});let d=await r.json();if(!d.length)throw new Error('Place not found. Try adding city or state.');return {lat:+d[0].lat,lon:+d[0].lon,name:d[0].display_name};}
async function searchPlace(){let q=document.getElementById('query').value.trim();if(!q)return;setMessage('Searching…');try{let p=await geocode(q);map.flyTo([p.lat,p.lon],17,{duration:1.1});if(destinationMarker)map.removeLayer(destinationMarker);destinationMarker=L.marker([p.lat,p.lon]).addTo(map).bindPopup(`<b>${esc(p.name)}</b>`).openPopup();setMessage(p.name);}catch(e){setMessage(e.message);}}
document.getElementById('search').onclick=searchPlace;document.getElementById('query').addEventListener('keydown',e=>{if(e.key==='Enter')searchPlace();});
async function buildRoute(){if(!userPosition){setMessage('First press the location button and allow GPS access.');return;}let q=document.getElementById('query').value.trim();if(!q){setMessage('Enter a destination first.');return;}try{setMessage('Finding a driving route…');let p=await geocode(q);let url=`https://router.project-osrm.org/route/v1/driving/${userPosition[1]},${userPosition[0]};${p.lon},${p.lat}?overview=full&geometries=geojson`;let r=await fetch(url);let d=await r.json();if(!d.routes?.length)throw new Error('No driving route found.');let route=d.routes[0];if(routeLayer)map.removeLayer(routeLayer);routeLayer=L.geoJSON(route.geometry,{style:{color:'#1769e0',weight:7,opacity:.9}}).addTo(map);if(destinationMarker)map.removeLayer(destinationMarker);destinationMarker=L.marker([p.lat,p.lon]).addTo(map).bindPopup(`<b>Destination</b><br>${esc(p.name)}`);map.fitBounds(routeLayer.getBounds(),{padding:[55,55]});setMessage(`${(route.distance/1000).toFixed(1)} km · about ${Math.round(route.duration/60)} min · ${p.name.split(',')[0]}`);}catch(e){setMessage(e.message||'Route request failed.');}}
document.getElementById('route').onclick=buildRoute;
setTimeout(()=>map.invalidateSize(),250);
window.addEventListener('resize',()=>setTimeout(()=>map.invalidateSize(),150));
</script></body></html>'''
    page = (page.replace('__HAZARDS__', payload).replace('__CENTER__', center_json).replace('__ZOOM__', str(int(zoom))))
    components.html(page, height=height, scrolling=False)

def table(data):
    view = data.copy()
    view["severity"] = view["severity"].map(lambda s: f"{BADGE.get(s, '⚪')} {s}")
    view["confidence"] = view["confidence"] * 100
    top = max(10.0, float(data["severity_score"].max() or 0)) if len(data) else 10.0
    config = {c: st.column_config.Column(c.replace("_", " ").title()) for c in view.columns}
    config.update({
        "hazard_id": st.column_config.TextColumn("Hazard ID"),
        "confidence": st.column_config.ProgressColumn("Confidence", format="%.1f%%", min_value=0, max_value=100),
        "severity_score": st.column_config.ProgressColumn("Severity score", format="%.2f", min_value=0, max_value=top),
        "latitude": st.column_config.NumberColumn("Latitude", format="%.6f"),
        "longitude": st.column_config.NumberColumn("Longitude", format="%.6f"),
    })
    st.dataframe(view, column_config=config, hide_index=True, width="stretch")

# ---------------- DATA + SESSION STATE ----------------
csv_files = sorted(OUTPUTS_DIR.glob("hazards_*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
video_files = sorted(RECORDINGS_DIR.glob("roadguard_*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)

run_csv = csv_files[0] if csv_files else None
picked = ORDER[:4]

if "page" not in st.session_state:
    st.session_state["page"] = "🗺️ Map"
if st.session_state.get("page") == "🌐 Driver network":
    st.session_state["page"] = "🌐 Driver Network"
if "manual_location" not in st.session_state:
    st.session_state["manual_location"] = None
if "gps_location" not in st.session_state:
    st.session_state["gps_location"] = None
if "map_search_result" not in st.session_state:
    st.session_state["map_search_result"] = None
if "rg_gps_state" not in st.session_state:
    st.session_state["rg_gps_state"] = GPSState()
if "ip_worker" not in st.session_state:
    st.session_state["ip_worker"] = None
if "gps_thread_stop" not in st.session_state:
    st.session_state["gps_thread_stop"] = None

# ---------------- FLOATING ACCOUNT ----------------
pic_path = user.get("pic")
if pic_path:
    pic_path = Path(pic_path).expanduser()
    if not pic_path.is_absolute():
        pic_path = BASE_DIR / pic_path
has_pic = bool(pic_path and pic_path.is_file())
if has_pic:
    pic_path = str(pic_path.resolve())
    mime = mimetypes.guess_type(pic_path)[0] or "image/png"
    b64 = base64.b64encode(Path(pic_path).read_bytes()).decode()
    avatar_url = f"data:{mime};base64,{b64}"
else:
    initials = "".join(w[0].upper() for w in user["display_name"].split()[:2]) or "U"
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
           f'<rect width="100" height="100" fill="#2f81f7"/>'
           f'<text x="50%" y="55%" font-size="42" font-family="Arial" font-weight="700" '
           f'fill="#ffffff" text-anchor="middle" dominant-baseline="middle">{html.escape(initials)}</text></svg>')
    b64 = base64.b64encode(svg.encode("utf-8")).decode()
    avatar_url = f"data:image/svg+xml;base64,{b64}"

st.markdown(f"""
<style>
.st-key-rg-account-panel-v2 [data-testid="stPopoverButton"],
.st-key-rg-account-panel-v2 [data-testid="stPopover"] > button {{
    width:54px !important; height:54px !important; min-width:54px !important; min-height:54px !important;
    border-radius:50% !important; padding:0 !important;
    background-image:url("{avatar_url}") !important; background-position:center !important;
    background-size:cover !important; background-repeat:no-repeat !important;
    border:3px solid white !important; box-shadow:0 3px 15px rgba(0,0,0,.4) !important;
    overflow:hidden !important; cursor:pointer !important; color:transparent !important; font-size:0 !important;
}}
.st-key-rg-account-panel-v2 [data-testid="stPopoverButton"] svg,
.st-key-rg-account-panel-v2 [data-testid="stPopover"] > button svg {{display:none !important;}}
.st-key-rg-account-panel-v2 [data-testid="stPopoverButton"] > *,
.st-key-rg-account-panel-v2 [data-testid="stPopover"] > button > * {{color:transparent !important; background:transparent !important;}}
.st-key-rg-account-panel-v2 [data-testid="stPopoverButton"]:hover,
.st-key-rg-account-panel-v2 [data-testid="stPopover"] > button:hover {{transform:scale(1.06); transition:.2s ease;}}
</style>
""", unsafe_allow_html=True)

with st.container(key="rg-account-panel-v2"):
    with st.popover(" ", help="Account and profile"):
        st.markdown("## My Account")
        if has_pic:
            st.image(pic_path, width=100)
        else:
            initials_disp = "".join(w[0].upper() for w in user["display_name"].split()[:2]) or "U"
            st.markdown(
                f'<div style="width:90px;height:90px;border-radius:50%;background:#4285F4;'
                f'color:white;display:flex;align-items:center;justify-content:center;'
                f'font-size:32px;font-weight:bold;">{html.escape(initials_disp)}</div>',
                unsafe_allow_html=True)
        st.markdown(f"### {html.escape(user['display_name'])}")
        st.caption(f"@{html.escape(user['username'])}")
        st.caption(f"Account type: {user['role'].title()}")
        st.divider()
        st.markdown("### ✏️ Edit Profile")
        new_name = st.text_input("Full name", value=user["display_name"], key="account_edit_name")
        uploaded = st.file_uploader("Change profile picture", type=["png", "jpg", "jpeg"], key="account_edit_picture")
        if st.button("Save profile", key="account_save_profile", use_container_width=True):
            if not new_name.strip():
                st.error("Name cannot be empty.")
            else:
                pic_saved = None
                if uploaded is not None:
                    ext = Path(uploaded.name).suffix.lower()
                    pic_saved_path = PROFILE_PIC_DIR / f"{user['username']}{ext}"
                    pic_saved_path.write_bytes(uploaded.getvalue())
                    pic_saved = str(pic_saved_path)
                update_profile(user["username"], display_name=new_name.strip(), pic_path=pic_saved)
                user["display_name"] = new_name.strip()
                if pic_saved:
                    user["pic"] = pic_saved
                st.session_state["user"] = user
                st.success("Profile updated successfully!")
                st.rerun()
        st.divider()
        st.markdown("### 🔐 Change Password")
        current_password = st.text_input("Current password", type="password", key="account_current_password")
        new_password = st.text_input("New password", type="password", key="account_new_password")
        confirm_password = st.text_input("Confirm new password", type="password", key="account_confirm_password")
        if st.button("Update password", key="account_update_password", use_container_width=True):
            stored_user = load_users().get(user["username"], {})
            if stored_user.get("password") != current_password:
                st.error("Current password is incorrect.")
            elif len(new_password) < 8:
                st.error("Password must contain at least 8 characters.")
            elif new_password != confirm_password:
                st.error("New passwords do not match.")
            else:
                update_profile(user["username"], password=new_password)
                st.success("Password updated successfully!")
                st.session_state.pop("account_current_password", None)
                st.session_state.pop("account_new_password", None)
                st.session_state.pop("account_confirm_password", None)
                st.rerun()
        st.divider()
        st.markdown("### Account Information")
        st.write("**Username:**", user["username"])
        st.write("**Role:**", user["role"].title())
        st.write("**Account status:** Active")
        st.divider()
        if st.button("🚪 Sign out", key="account_logout", use_container_width=True):
            worker = st.session_state.get("ip_worker")
            if worker:
                worker.stop()
            st.session_state.clear()
            st.rerun()

# ---------------- FLOATING MENU ----------------
with st.container(key="floating-menu"):
    with st.popover("☰  Menu", help="ROADGUARD AI Navigation"):
        st.markdown("### 🚧 ROADGUARD AI")
        st.caption("Smart Road Safety System")
        pages = ["🗺️ Map", "📹 Live Dashcam", "🎥 Evidence & Video", "🌐 Driver Network"]
        if user.get("role") == "admin":
            pages.insert(2, "🛠️ Maintenance")
        current_page = st.session_state.get("page", "🗺️ Map")
        selected_page = st.radio("Navigation", pages,
            index=pages.index(current_page) if current_page in pages else 0,
            key="floating_menu_nav")
        if selected_page != current_page:
            st.session_state["page"] = selected_page
            st.rerun()
        if selected_page == "🗺️ Map":
            st.divider()
            st.markdown("**Map Settings**")
            if csv_files:
                run_csv = st.selectbox("Detection Run", csv_files,
                    format_func=lambda p: f"{p.stem.removeprefix('hazards_')} ({datetime.fromtimestamp(p.stat().st_mtime):%d %b, %H:%M})",
                    key="floating_run_select")
            else:
                run_csv = None
                st.caption("No detection CSV yet. Start a camera session to create one.")
            picked = st.multiselect("Severity", ORDER[:4], default=ORDER[:4], key="sev_filter")
            if not picked:
                picked = ORDER[:4]

# ---------------- LOAD DETECTION DATA SAFELY ----------------
if run_csv is not None:
    try:
        df = pd.read_csv(run_csv)
    except Exception as exc:
        st.error(f"Could not read {run_csv.name}: {exc}")
        df = pd.DataFrame()
else:
    df = pd.DataFrame(columns=["hazard_id", "timestamp", "damage_type", "confidence", "severity",
                               "severity_score", "latitude", "longitude", "gps_source", "evidence_path"])

if SHARED_FILE.exists():
    try:
        shared_list = json.loads(SHARED_FILE.read_text(encoding="utf-8"))
        if not isinstance(shared_list, list):
            shared_list = []
    except Exception:
        shared_list = []
else:
    shared_list = []

if "severity" not in df.columns:
    df["severity"] = "UNKNOWN"
df["severity"] = df["severity"].fillna("UNKNOWN").astype(str).str.upper().str.strip()
if "severity_score" not in df.columns:
    df["severity_score"] = df["severity"].map({"LOW": 2, "MEDIUM": 4, "HIGH": 6, "CRITICAL": 8}).fillna(2.0)
if "hazard_id" not in df.columns:
    df["hazard_id"] = [f"H{i+1:03d}" for i in range(len(df))]
df["hazard_id"] = df["hazard_id"].astype(str)
if "latitude" not in df.columns:
    df["latitude"] = pd.NA
if "longitude" not in df.columns:
    df["longitude"] = pd.NA
shown = df[df["severity"].isin(picked) | (df["severity"] == "UNKNOWN")].copy()
stamp = run_csv.stem.removeprefix("hazards_") if run_csv is not None else ""
run_video = next((v for v in video_files if stamp and stamp in v.stem), None)
counts = df["severity"].value_counts()
crit, high = int(counts.get("CRITICAL", 0)), int(counts.get("HIGH", 0))

gps_state = st.session_state["rg_gps_state"]


def _extract_browser_fix(value):
    if not isinstance(value, dict):
        return
    coords = value.get("coords") if isinstance(value.get("coords"), dict) else value
    lat = coords.get("latitude", coords.get("lat"))
    lon = coords.get("longitude", coords.get("lon"))
    accuracy = coords.get("accuracy")
    if lat is not None and lon is not None:
        gps_state.update(lat, lon, accuracy, "SMARTPHONE_BROWSER_GPS")


def _start_external_gps(port, baud):
    stop_event = threading.Event()
    def runner():
        try:
            import serial
            import pynmea2
            with serial.Serial(port, int(baud), timeout=1) as ser:
                while not stop_event.is_set():
                    line = ser.readline().decode("ascii", errors="ignore").strip()
                    if not line.startswith("$"):
                        continue
                    try:
                        msg = pynmea2.parse(line)
                        if getattr(msg, "latitude", 0) and getattr(msg, "longitude", 0):
                            gps_state.update(msg.latitude, msg.longitude, None, "EXTERNAL_NMEA_GPS")
                    except Exception:
                        continue
        except Exception as exc:
            print(f"ROADGUARD external GPS error: {exc}")
    thread = threading.Thread(target=runner, daemon=True, name="roadguard-external-gps")
    thread.start()
    return stop_event, thread


# ---------------- ROUTER ----------------
page = st.session_state.get("page", "🗺️ Map")

if page == "🗺️ Map":
    current_fix = gps_state.get()
    if current_fix[0] is not None:
        map_center = (current_fix[0], current_fix[1])
    elif st.session_state.get("map_search_result"):
        map_center = tuple(st.session_state["map_search_result"][:2])
    elif len(df) and df["latitude"].notna().any() and df["longitude"].notna().any():
        first = df.dropna(subset=["latitude", "longitude"]).iloc[0]
        map_center = (float(first["latitude"]), float(first["longitude"]))
    else:
        map_center = (26.9124, 75.7873)
    render_leaflet_map(shown, center=map_center, zoom=16, height=1000)

elif page == "📹 Live Dashcam":
    st.markdown("## 📹 ROADGUARD AI — Live Dashcam")
    st.caption("Connect an IP camera or use this device's camera. YOLO detections are recorded with GPS when a fix is available.")

    try:
        from streamlit_geolocation import st_geolocation
        st.markdown("### Smartphone GPS")
        browser_fix = st_geolocation()
        _extract_browser_fix(browser_fix)
    except ImportError:
        st.info("For one-click browser GPS, install streamlit-geolocation. External NMEA GPS and manual GPS are also supported.")
    except Exception as exc:
        st.caption(f"Browser GPS component: {exc}")

    gps_col1, gps_col2 = st.columns([1, 1])
    with gps_col1:
        st.markdown("**Manual GPS fallback**")
        with st.form("manual_gps_form"):
            manual_lat = st.number_input("Latitude", min_value=-90.0, max_value=90.0, value=26.9124, format="%.6f")
            manual_lon = st.number_input("Longitude", min_value=-180.0, max_value=180.0, value=75.7873, format="%.6f")
            manual_submit = st.form_submit_button("Use manual coordinates")
        if manual_submit:
            gps_state.update(manual_lat, manual_lon, None, "MANUAL_GPS")
            st.success("Manual GPS position set.")
    with gps_col2:
        st.markdown("**External GPS receiver (NMEA)**")
        with st.form("external_gps_form"):
            gps_port = st.text_input("Serial port", value="COM3", help="Windows example: COM3. Linux example: /dev/ttyUSB0")
            gps_baud = st.selectbox("Baud rate", [4800, 9600, 38400, 115200], index=1)
            gps_start = st.form_submit_button("Start external GPS")
        if gps_start:
            old = st.session_state.get("external_gps_stop")
            if old:
                old.set()
            stop_event, gps_thread = _start_external_gps(gps_port.strip(), gps_baud)
            st.session_state["external_gps_stop"] = stop_event
            st.session_state["external_gps_thread"] = gps_thread
            st.success("External GPS reader started. Waiting for NMEA fix.")
        if st.button("Stop external GPS", key="stop_external_gps"):
            old = st.session_state.get("external_gps_stop")
            if old:
                old.set()
            st.info("External GPS reader stopped.")

    lat, lon, accuracy, gps_source, gps_updated = gps_state.get()
    if lat is not None:
        age = max(0, int(time.time() - gps_updated)) if gps_updated else 0
        st.success(f"GPS fix: {lat:.6f}, {lon:.6f} · {gps_source} · updated {age}s ago" + (f" · ±{accuracy:.0f} m" if accuracy else ""))
    else:
        st.warning("No GPS fix yet. Detection still works, but CSV GPS columns will remain blank until a GPS source provides coordinates.")

    st.divider()
    camera_mode = st.radio("Camera source", ["IP Camera", "This device / Smartphone Camera"], horizontal=True, key="camera_mode")

    if camera_mode == "IP Camera":
        st.markdown("### Connect IP camera")
        st.caption("Use the camera's RTSP or HTTP/MJPEG stream URL. The camera must be reachable from the computer running Streamlit.")
        with st.form("ip_camera_connect_form"):
            ip_url = st.text_input("Camera stream URL", placeholder="rtsp://192.168.1.100:554/stream", type="password")
            ip_conf = st.slider("YOLO confidence threshold", 0.10, 0.90, 0.35, 0.05)
            connect_ip = st.form_submit_button("🔌 Connect and start detection", use_container_width=True)
        if connect_ip:
            if not ip_url.strip():
                st.error("Enter the camera's RTSP / HTTP / MJPEG URL.")
            else:
                old_worker = st.session_state.get("ip_worker")
                if old_worker:
                    old_worker.stop()
                try:
                    engine = RoadGuardEngine(gps_state, source_name="IP Camera", confidence=ip_conf)
                    worker = IPCameraWorker(ip_url.strip(), engine)
                    st.session_state["ip_worker"] = worker
                    worker.start()
                    st.session_state["ip_camera_url_label"] = "Connected camera (URL hidden)"
                    st.success("Camera worker started. Waiting for the first frame…")
                except Exception as exc:
                    st.error(f"Could not start camera: {exc}")
        worker = st.session_state.get("ip_worker")
        if worker:
            if st.button("⏹ Stop IP camera", key="stop_ip_camera", type="secondary"):
                worker.stop()
                st.session_state["ip_worker"] = None
                st.success("Camera stopped. Recording and CSV were closed safely.")
                st.rerun()

            @st.fragment(run_every=1.0)
            def ip_camera_monitor():
                current_worker = st.session_state.get("ip_worker")
                if not current_worker:
                    st.info("No IP camera session is running.")
                    return
                frame_bytes = current_worker.get_frame()
                if frame_bytes:
                    st.image(frame_bytes, caption="Live annotated IP camera feed", use_container_width=True)
                elif current_worker.error:
                    st.error(current_worker.error)
                else:
                    st.info("Connecting to camera and waiting for frames…")
                eng = current_worker.engine
                m1, m2, m3 = st.columns(3)
                m1.metric("Camera", "Online" if current_worker.connected else "Connecting / Offline")
                m2.metric("Frames processed", eng.frame_idx)
                m3.metric("Hazards detected", eng.hazard_count)
                if eng.error:
                    st.warning(f"YOLO processing warning: {eng.error}")
                if eng.frame_idx:
                    st.caption(f"Recording: {eng.video_path.name} · CSV: {eng.csv_path.name}")
            ip_camera_monitor()
        else:
            st.info("Enter the stream URL and select Connect and start detection.")

    else:
        st.markdown("### Smartphone / laptop camera")
        st.caption("Allow camera permission in your browser. On a phone, open this app using HTTPS; localhost is supported for local testing.")
        try:
            from streamlit_webrtc import webrtc_streamer, WebRtcMode
            processor_factory = make_webrtc_processor(gps_state)
            webrtc_ctx = webrtc_streamer(
                key="roadguard-smartphone-camera",
                mode=WebRtcMode.SENDRECV,
                video_processor_factory=processor_factory,
                media_stream_constraints={"video": {"facingMode": "environment"}, "audio": False},
                async_processing=True,
            )
            if webrtc_ctx.state.playing:
                st.success("Camera stream active. YOLO processing and recording are running.")
                processor = webrtc_ctx.video_processor
                if processor and getattr(processor, "engine", None):
                    e = processor.engine
                    c1, c2 = st.columns(2)
                    c1.metric("Frames processed", e.frame_idx)
                    c2.metric("Hazards detected", e.hazard_count)
                    st.caption(f"Recording: {e.video_path.name} · CSV: {e.csv_path.name}")
                    if e.error:
                        st.warning(e.error)
            else:
                st.info("Press START in the camera panel above to begin the smartphone camera stream.")
        except ImportError:
            st.error("Smartphone camera streaming requires streamlit-webrtc and av. Install the updated requirements.txt.")
        except Exception as exc:
            st.error(f"Could not initialize smartphone camera: {exc}")

    st.divider()
    st.markdown("### Latest camera outputs")
    latest_csv = sorted(OUTPUTS_DIR.glob("hazards_*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
    latest_video = sorted(RECORDINGS_DIR.glob("roadguard_*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
    a, b = st.columns(2)
    a.metric("Detection CSV files", len(latest_csv))
    b.metric("Saved recordings", len(latest_video))

elif page == "🛠️ Maintenance":
    st.markdown("## 🛠️ Maintenance Report")
    kpis([("Repair immediately", crit, "crit" if crit else ""),
          ("Within 48 hours", high, ""), ("Next cycle", int(counts.get("MEDIUM", 0)), ""),
          ("Monitor", int(counts.get("LOW", 0)), "")])
    if df.empty:
        st.info("No detections yet. Start a camera session to generate a maintenance report.")
    else:
        choice = st.radio("Report contents", ["All hazards", "Critical and high only", "Critical only"], horizontal=True)
        report = df.sort_values("severity_score", ascending=False).copy()
        report["recommended_action"] = report["severity"].map(ACTIONS).fillna("Monitor / low priority")
        if choice != "All hazards":
            keep = ["CRITICAL"] if choice == "Critical only" else ["CRITICAL", "HIGH"]
            report = report[report["severity"].isin(keep)]
        table(report)
        st.download_button(f"📥 Download report ({len(report)} rows, CSV)", report.to_csv(index=False).encode("utf-8"),
                           file_name=f"roadguard_priority_report_{run_csv.stem if run_csv else 'latest'}.csv",
                           mime="text/csv", disabled=report.empty)

elif page == "🎥 Evidence & Video":
    st.markdown("## 🎥 Evidence & Video")
    latest_videos = sorted(RECORDINGS_DIR.glob("roadguard_*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
    selected_video = st.selectbox("Recording", latest_videos, format_func=lambda p: p.name) if latest_videos else None
    if selected_video:
        st.video(str(selected_video))
    else:
        st.info("No recordings yet. Start a camera session first.")
    st.markdown("### Evidence images")
    images = sorted(EVIDENCE_DIR.glob("*.jpg"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not images:
        st.info("No evidence images found yet.")
    else:
        limit = st.slider("Images to display", 4, min(40, max(4, len(images))), min(12, max(4, len(images))), step=4)
        cols = st.columns(4)
        for i, image_path in enumerate(images[:limit]):
            with cols[i % 4]:
                st.image(str(image_path), caption=image_path.name, use_container_width=True)
    if csv_files:
        st.markdown("### Detection CSV")
        selected_csv = st.selectbox("CSV file", csv_files, format_func=lambda p: p.name, key="evidence_csv_select")
        csv_data = pd.read_csv(selected_csv)
        st.dataframe(csv_data, use_container_width=True, hide_index=True)
        st.download_button("Download selected CSV", csv_data.to_csv(index=False).encode("utf-8"),
                           file_name=selected_csv.name, mime="text/csv")

elif page == "🌐 Driver Network":
    st.markdown("## 🌐 Driver Network")
    if not shared_list:
        st.info("No shared hazards yet. Start a camera session with a GPS fix to publish GPS-tagged detections.")
    else:
        shared_df = pd.DataFrame(shared_list)
        mine = (shared_df["reported_by"].isin(["IP Camera", "Smartphone Camera", "ThisCar"])).sum() if "reported_by" in shared_df else 0
        kpis([("Total shared", len(shared_df), ""), ("Reported by this device", int(mine), ""),
              ("Reported by others", len(shared_df) - int(mine), "")])
        if {"lat", "lon"} <= set(shared_df.columns):
            valid_shared = shared_df.dropna(subset=["lat", "lon"]).copy()
            if len(valid_shared):
                valid_shared = valid_shared.rename(columns={"lat": "latitude", "lon": "longitude"})
                render_leaflet_map(valid_shared, center=(float(valid_shared.iloc[0]["latitude"]),
                                                         float(valid_shared.iloc[0]["longitude"])), height=650)
        st.dataframe(shared_df, hide_index=True, use_container_width=True)