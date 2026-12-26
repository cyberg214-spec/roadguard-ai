import cv2
import csv
import time
import torch
import math
import json
import argparse
from pathlib import Path
from datetime import datetime
from ultralytics import YOLO

# Text-to-speech (offline)
try:
    import pyttsx3
    tts = pyttsx3.init()
    tts.setProperty("rate", 170)
except Exception:
    tts = None

# OCR (optional, for speed limit signs)
try:
    import easyocr
    ocr_reader = easyocr.Reader(["en"], gpu=torch.cuda.is_available())
except Exception:
    ocr_reader = None

# =====================================================
# 1. PROJECT CONFIGURATION
# =====================================================

BASE_DIR = Path(__file__).resolve().parent

MODEL_PATH = BASE_DIR / "models" / "road_damage.pt"
DEFAULT_VIDEO_PATH = BASE_DIR / "data" / "dashcam_sample_h264.mp4"
OUTPUT_DIR = BASE_DIR / "outputs"
VIDEO_DIR = OUTPUT_DIR / "recordings"
EVIDENCE_DIR = OUTPUT_DIR / "evidence"
SHARED_FILE = OUTPUT_DIR / "shared_hazards.json"
GPS_FILE = OUTPUT_DIR / "current_gps.json"

VIDEO_DIR.mkdir(parents=True, exist_ok=True)
EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)

GPS_START_LAT = 26.9124
GPS_START_LON = 75.7873
GPS_STEP_DEG = 0.00022

CONFIDENCE_THRESHOLD = 0.35
IMAGE_SIZE = 640
FRAME_SKIP = 2
DUPLICATE_COOLDOWN_SEC = 10
TURN_ALERT_COOLDOWN = 15

SEVERITY_BASE = {
    "D00-LongitudinalCrack": 1,
    "D10-TransverseCrack": 2,
    "D20-AlligatorCrack": 3,
    "D40-Pothole": 4,
}

def calculate_severity(class_name: str, confidence: float) -> str:
    base = SEVERITY_BASE.get(class_name, 2)
    score = base * confidence * 2.5
    if score >= 7: return "CRITICAL"
    if score >= 5: return "HIGH"
    if score >= 3: return "MEDIUM"
    return "LOW"

def haversine_m(lat1, lon1, lat2, lon2):
    R = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp/2)**2 + math.cos(p1)*math.cos(p2)*math.sin(dl/2)**2
    return 2 * R * math.asin(math.sqrt(a))

def speak(text: str):
    print(f"[VOICE] {text}")
    if tts:
        try:
            tts.say(text)
            tts.runAndWait()
        except Exception:
            pass

def load_shared_hazards():
    if SHARED_FILE.exists():
        try:
            with open(SHARED_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []
    return []

def save_shared_hazards(data):
    with open(SHARED_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def read_current_gps():
    """Read the latest GPS fix shared by the ROADGUARD Streamlit app."""
    try:
        if GPS_FILE.exists():
            with open(GPS_FILE, "r", encoding="utf-8") as f:
                fix = json.load(f)
            # Reject stale fixes older than 30 seconds.
            if time.time() - float(fix.get("updated", 0)) <= 30:
                return fix
    except Exception:
        pass
    return None

# =====================================================
# ARGUMENT PARSING
# =====================================================

parser = argparse.ArgumentParser()
parser.add_argument("--source", type=str, default=str(DEFAULT_VIDEO_PATH))
parser.add_argument("--max-frames", type=int, default=0)
args = parser.parse_args()

VIDEO_SOURCE = args.source
IS_STREAM = VIDEO_SOURCE.startswith(("http://", "https://", "rtsp://"))

# =====================================================
# 2. SETUP
# =====================================================

device = "cuda" if torch.cuda.is_available() else "cpu"
print(f"Using device: {device}")
if device == "cuda":
    print(f"GPU: {torch.cuda.get_device_name(0)}")

print("Loading ROADGUARD AI model...")
model = YOLO(str(MODEL_PATH))
print("Model loaded successfully!")

cap = cv2.VideoCapture(VIDEO_SOURCE)
if not cap.isOpened():
    raise RuntimeError(f"Could not open video source: {VIDEO_SOURCE}")

src_fps = cap.get(cv2.CAP_PROP_FPS)
if not src_fps or src_fps <= 0 or src_fps > 120:
    src_fps = 25.0
width  = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
if width == 0 or height == 0:
    ret, temp = cap.read()
    if not ret:
        raise RuntimeError("Connected but no frames received.")
    height, width = temp.shape[:2]
    cap.release()
    cap = cv2.VideoCapture(VIDEO_SOURCE)

timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
out_video_path = VIDEO_DIR / f"roadguard_{timestamp}.mp4"
writer = cv2.VideoWriter(str(out_video_path), cv2.VideoWriter_fourcc(*"mp4v"), src_fps, (width, height))

csv_path = OUTPUT_DIR / f"hazards_{timestamp}.csv"
csv_file = open(csv_path, "w", newline="")
csv_writer = csv.writer(csv_file)
csv_writer.writerow([
    "hazard_id", "timestamp", "damage_type", "confidence",
    "severity", "severity_score",
    "latitude", "longitude", "gps_source", "evidence_path"
])

# Load shared hazards from other drivers
shared_hazards = load_shared_hazards()
my_new_hazards = []

# =====================================================
# 3. DETECTION LOOP
# =====================================================

last_seen = {}
hazard_count = 0
frame_idx = 0
last_results = None
critical_alert_frames = 0
last_turn_alert_time = 0
last_speed_sign_time = 0

print("\nROADGUARD AI DASHCAM STARTED")
print("Press Q in the video window to stop.\n")

start_time = time.time()

while True:
    ret, frame = cap.read()
    if not ret:
        break

    if IS_STREAM and (frame.shape[1] != width or frame.shape[0] != height):
        frame = cv2.resize(frame, (width, height))

    annotated = frame.copy()

    # --- YOLO every FRAME_SKIP ---
    if frame_idx % FRAME_SKIP == 0:
        results = model.predict(source=frame, conf=CONFIDENCE_THRESHOLD,
                                imgsz=IMAGE_SIZE, device=device, verbose=False)
        last_results = results
    else:
        results = last_results

    # --- Road Damage Detection ---
    if results and results[0].boxes is not None:
        for box in results[0].boxes:
            cls_id = int(box.cls[0])
            conf = float(box.conf[0])
            class_name = model.names[cls_id]
            x1, y1, x2, y2 = map(int, box.xyxy[0])

            now = time.time()
            if class_name in last_seen and (now - last_seen[class_name]) < DUPLICATE_COOLDOWN_SEC:
                continue
            last_seen[class_name] = now

            severity = calculate_severity(class_name, conf)
            score = SEVERITY_BASE.get(class_name, 2) * conf * 2.5

            if severity == "CRITICAL":
                critical_alert_frames = 90

            color = {"CRITICAL": (0, 0, 255), "HIGH": (0, 140, 255),
                     "MEDIUM": (0, 255, 255), "LOW": (0, 255, 0)}.get(severity, (0, 255, 0))

            cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 2)
            cv2.putText(annotated, f"{class_name} {conf*100:.1f}% [{severity}]",
                        (x1, max(y1 - 8, 15)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2)

            gps_fix = read_current_gps()
            lat = gps_fix.get("lat") if gps_fix else None
            lon = gps_fix.get("lon") if gps_fix else None
            gps_source = gps_fix.get("source", "SHARED_GPS") if gps_fix else "UNAVAILABLE"

            ev_name = f"{timestamp}_{hazard_count+1}_{class_name}.jpg"
            ev_path = EVIDENCE_DIR / ev_name
            cv2.imwrite(str(ev_path), annotated)

            csv_writer.writerow([
                f"H{hazard_count+1:03d}",
                datetime.now().isoformat(timespec="seconds"),
                class_name, f"{conf:.4f}", severity, f"{score:.2f}",
                f"{lat:.6f}" if lat is not None else "",
                f"{lon:.6f}" if lon is not None else "", gps_source, str(ev_path)
            ])
            csv_file.flush()

            # Add to shared network (so other drivers know)
            if lat is not None and lon is not None:
                my_new_hazards.append({
                    "type": class_name,
                    "severity": severity,
                    "lat": lat,
                    "lon": lon,
                    "reported_by": "ThisCar",
                    "time": datetime.now().isoformat(timespec="seconds")
                })

            # Voice warning for high/critical
            if severity in ("HIGH", "CRITICAL"):
                speak(f"Warning. {severity} {class_name.replace('-', ' ')} detected ahead.")

            hazard_count += 1
            gps_label = f"{lat:.6f}, {lon:.6f}" if lat is not None and lon is not None else "GPS unavailable"
            print(f"HAZARD #{hazard_count}: {class_name} ({conf*100:.1f}%) "
                  f"SEVERITY={severity} @ {gps_label}")

    # --- Shared Hazard Check (other drivers) ---
    current_fix = read_current_gps()
    if current_fix:
        cur_lat, cur_lon = float(current_fix["lat"]), float(current_fix["lon"])
        for sh in shared_hazards:
            try:
                dist = haversine_m(cur_lat, cur_lon, float(sh["lat"]), float(sh["lon"]))
                if dist < 100 and sh.get("_warned") is None:
                    speak(f"Other drivers reported {sh['type']} ahead in {dist:.0f} meters.")
                    sh["_warned"] = True
            except (KeyError, TypeError, ValueError):
                continue

    # --- Simple Turn Detection (edge-based heuristic) ---
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(blur, 50, 150)
    h, w = edges.shape
    left_edge = edges[int(h*0.6):h, :w//2].mean()
    right_edge = edges[int(h*0.6):h, w//2:].mean()
    now = time.time()
    if (left_edge - right_edge) > 25 or (right_edge - left_edge) > 25:
        if now - last_turn_alert_time > TURN_ALERT_COOLDOWN:
            direction = "right" if left_edge > right_edge else "left"
            speak(f"Sharp turn {direction} ahead. Drive carefully.")
            last_turn_alert_time = now
            cv2.putText(annotated, f"TURN {direction.upper()} AHEAD",
                        (w - 320, 80), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2)

    # --- Speed Limit Sign Reading (optional OCR) ---
    if ocr_reader and frame_idx % 30 == 0:  # every ~1 sec
        roi = frame[:int(height*0.5), :]
        try:
            ocr_results = ocr_reader.readtext(roi)
            for (_, text, prob) in ocr_results:
                if prob > 0.6 and any(ch.isdigit() for ch in text) and len(text) <= 3:
                    now = time.time()
                    if now - last_speed_sign_time > 15:
                        speak(f"Speed limit sign detected: {text}")
                        last_speed_sign_time = now
                    cv2.putText(annotated, f"SPEED {text}",
                                (10, height - 20), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 0), 2)
        except Exception:
            pass

    # --- HUD + Critical Banner ---
    frame_label = f"Frame {frame_idx}" if not IS_STREAM else "LIVE"
    cv2.putText(annotated, f"ROADGUARD AI | {frame_label} | Hazards: {hazard_count}",
                (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 0), 2)

    if critical_alert_frames > 0:
        text = "!! CRITICAL ROAD HAZARD DETECTED !!"
        (tw, _), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.85, 2)
        x_center = (width - tw) // 2
        cv2.rectangle(annotated, (x_center - 10, 45), (x_center + tw + 10, 85), (0, 0, 200), -1)
        cv2.putText(annotated, text, (x_center, 75),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.85, (255, 255, 255), 2)
        critical_alert_frames -= 1

    writer.write(annotated)
    cv2.imshow("ROADGUARD AI - Dashcam", annotated)

    if cv2.waitKey(1) & 0xFF == ord("q"):
        break

    frame_idx += 1
    if args.max_frames > 0 and frame_idx >= args.max_frames:
        break

# =====================================================
# 4. CLEANUP + SHARE HAZARDS
# =====================================================

# Merge my new hazards with the shared list (dedup by type+lat+lon)
existing_keys = {(h["type"], round(h["lat"], 5), round(h["lon"], 5)) for h in shared_hazards}
for h in my_new_hazards:
    key = (h["type"], round(h["lat"], 5), round(h["lon"], 5))
    if key not in existing_keys:
        shared_hazards.append(h)
        existing_keys.add(key)

save_shared_hazards(shared_hazards)

cap.release()
writer.release()
csv_file.close()
cv2.destroyAllWindows()

print("\n" + "="*50)
print("ROADGUARD AI SESSION COMPLETE")
print("="*50)
print(f"Processed frames : {frame_idx}")
print(f"Video saved      : {out_video_path}")
print(f"CSV saved        : {csv_path}")
print(f"Shared hazards DB: {SHARED_FILE} ({len(shared_hazards)} entries)")
print(f"Total hazards    : {hazard_count}")