"""ROADGUARD AI camera, YOLO, recording, evidence and GPS engine.

This module is deliberately separate from dashcam.py: importing dashcam.py would
execute its command-line detection loop. Both applications use the same output
folders and compatible CSV/shared-hazard formats.
"""
from __future__ import annotations

import csv
import json
import math
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

import cv2

BASE_DIR = Path(__file__).resolve().parent
MODEL_PATH = BASE_DIR / "models" / "road_damage.pt"
OUTPUT_DIR = BASE_DIR / "outputs"
VIDEO_DIR = OUTPUT_DIR / "recordings"
EVIDENCE_DIR = OUTPUT_DIR / "evidence"
SHARED_FILE = OUTPUT_DIR / "shared_hazards.json"
GPS_FILE = OUTPUT_DIR / "current_gps.json"
for _p in (OUTPUT_DIR, VIDEO_DIR, EVIDENCE_DIR):
    _p.mkdir(parents=True, exist_ok=True)

CONFIDENCE_THRESHOLD = 0.35
IMAGE_SIZE = 640
FRAME_SKIP = 2
DUPLICATE_COOLDOWN_SEC = 10
SEVERITY_BASE = {
    "D00-LongitudinalCrack": 1,
    "D10-TransverseCrack": 2,
    "D20-AlligatorCrack": 3,
    "D40-Pothole": 4,
}


def calculate_severity(class_name: str, confidence: float) -> tuple[str, float]:
    score = SEVERITY_BASE.get(class_name, 2) * confidence * 2.5
    if score >= 7:
        return "CRITICAL", score
    if score >= 5:
        return "HIGH", score
    if score >= 3:
        return "MEDIUM", score
    return "LOW", score


def load_shared_hazards():
    try:
        if SHARED_FILE.exists():
            data = json.loads(SHARED_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
    except Exception:
        pass
    return []


def append_shared_hazard(hazard: dict):
    # Read/modify/write under a process lock to avoid concurrent camera writes.
    with _SHARED_LOCK:
        items = load_shared_hazards()
        key = (hazard["type"], round(float(hazard["lat"]), 5), round(float(hazard["lon"]), 5))
        existing = {
            (h.get("type"), round(float(h.get("lat", 0)), 5), round(float(h.get("lon", 0)), 5))
            for h in items if h.get("lat") is not None and h.get("lon") is not None
        }
        if key not in existing:
            items.append(hazard)
            tmp = SHARED_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(items, indent=2), encoding="utf-8")
            tmp.replace(SHARED_FILE)


_SHARED_LOCK = threading.Lock()


class GPSState:
    """Thread-safe latest-fix container. Coordinates are WGS84 decimal degrees."""
    def __init__(self):
        self._lock = threading.Lock()
        self._lat = self._lon = self._accuracy = None
        self._source = "Unavailable"
        self._updated = None

    def update(self, lat, lon, accuracy=None, source="GPS"):
        try:
            lat, lon = float(lat), float(lon)
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                return
        except (TypeError, ValueError):
            return
        updated = time.time()
        with self._lock:
            self._lat, self._lon = lat, lon
            self._accuracy = float(accuracy) if accuracy is not None else None
            self._source = source
            self._updated = updated
        # Keep a tiny interoperable GPS snapshot so the standalone dashcam.py
        # process can use the same live fix when it runs beside the Streamlit app.
        try:
            payload = {"lat": lat, "lon": lon, "accuracy": accuracy,
                       "source": source, "updated": updated}
            tmp = GPS_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            tmp.replace(GPS_FILE)
        except Exception:
            pass

    def get(self):
        with self._lock:
            return self._lat, self._lon, self._accuracy, self._source, self._updated


class RoadGuardEngine:
    """Processes BGR frames, annotates YOLO detections and writes compatible outputs."""
    def __init__(self, gps_state: GPSState, source_name="Camera", confidence=CONFIDENCE_THRESHOLD):
        self.gps_state = gps_state
        self.source_name = source_name
        self.confidence = float(confidence)
        self.lock = threading.RLock()
        self.model = None
        self.writer = None
        self.csv_handle = None
        self.csv_writer = None
        self.timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.video_path = VIDEO_DIR / f"roadguard_{self.timestamp}.mp4"
        self.csv_path = OUTPUT_DIR / f"hazards_{self.timestamp}.csv"
        self.frame_idx = 0
        self.hazard_count = 0
        self.last_seen = {}
        self.last_annotated = None
        self.error = None
        self.started_at = time.time()
        self.closed = False
        self._device = "cpu"
        self._init_model()

    def _init_model(self):
        if not MODEL_PATH.is_file():
            raise FileNotFoundError(f"YOLO model not found: {MODEL_PATH}")
        try:
            import torch
            self._device = "cuda" if torch.cuda.is_available() else "cpu"
        except Exception:
            self._device = "cpu"
        from ultralytics import YOLO
        self.model = YOLO(str(MODEL_PATH))

    def _open_outputs(self, frame):
        if self.writer is not None:
            return
        h, w = frame.shape[:2]
        fps = 20.0
        self.writer = cv2.VideoWriter(
            str(self.video_path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h)
        )
        if not self.writer.isOpened():
            self.writer = None
            raise RuntimeError("Could not create MP4 recording. Check the outputs/recordings folder and codec support.")
        self.csv_handle = open(self.csv_path, "w", newline="", encoding="utf-8")
        self.csv_writer = csv.writer(self.csv_handle)
        self.csv_writer.writerow([
            "hazard_id", "timestamp", "damage_type", "confidence", "severity",
            "severity_score", "latitude", "longitude", "gps_source", "evidence_path"
        ])
        self.csv_handle.flush()

    def process_frame(self, frame):
        with self.lock:
            if self.closed:
                return frame
            self._open_outputs(frame)
            annotated = frame.copy()
            try:
                if self.frame_idx % FRAME_SKIP == 0:
                    results = self.model.predict(
                        source=frame, conf=self.confidence, imgsz=IMAGE_SIZE,
                        device=self._device, verbose=False
                    )
                    result = results[0] if results else None
                else:
                    result = None
                if result is not None and result.boxes is not None:
                    for box in result.boxes:
                        cls_id = int(box.cls[0])
                        conf = float(box.conf[0])
                        class_name = str(self.model.names.get(cls_id, f"class_{cls_id}"))
                        x1, y1, x2, y2 = map(int, box.xyxy[0])
                        severity, score = calculate_severity(class_name, conf)
                        color = {
                            "CRITICAL": (0, 0, 255), "HIGH": (0, 140, 255),
                            "MEDIUM": (0, 220, 255), "LOW": (0, 190, 0)
                        }.get(severity, (180, 180, 180))
                        cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 2)
                        cv2.putText(annotated, f"{class_name} {conf*100:.1f}% [{severity}]",
                                    (x1, max(y1 - 8, 18)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2)
                        now = time.time()
                        dedupe_key = class_name
                        if now - self.last_seen.get(dedupe_key, 0) < DUPLICATE_COOLDOWN_SEC:
                            continue
                        self.last_seen[dedupe_key] = now
                        lat, lon, accuracy, gps_source, gps_updated = self.gps_state.get()
                        # Never fabricate a coordinate. Blank GPS fields mean no fix was available.
                        lat_text = f"{lat:.6f}" if lat is not None else ""
                        lon_text = f"{lon:.6f}" if lon is not None else ""
                        hazard_id = f"H{self.hazard_count + 1:03d}"
                        now_text = datetime.now().isoformat(timespec="seconds")
                        evidence_path = EVIDENCE_DIR / f"{self.timestamp}_{self.hazard_count+1}_{class_name}.jpg"
                        cv2.imwrite(str(evidence_path), annotated)
                        self.csv_writer.writerow([
                            hazard_id, now_text, class_name, f"{conf:.4f}", severity,
                            f"{score:.2f}", lat_text, lon_text,
                            gps_source if lat is not None else "UNAVAILABLE", str(evidence_path)
                        ])
                        self.csv_handle.flush()
                        if lat is not None and lon is not None:
                            append_shared_hazard({
                                "type": class_name, "severity": severity,
                                "lat": lat, "lon": lon, "reported_by": self.source_name,
                                "time": now_text, "hazard_id": hazard_id
                            })
                        self.hazard_count += 1
                label = f"ROADGUARD AI | {self.source_name} | Hazards: {self.hazard_count}"
                cv2.putText(annotated, label, (10, 28), cv2.FONT_HERSHEY_SIMPLEX,
                            0.65, (0, 220, 100), 2)
                self.writer.write(annotated)
                self.frame_idx += 1
                self.last_annotated = annotated
                return annotated
            except Exception as exc:
                self.error = str(exc)
                # Keep returning the camera frame if inference fails; UI can show the error.
                return annotated

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            if self.writer is not None:
                self.writer.release()
                self.writer = None
            if self.csv_handle is not None:
                self.csv_handle.flush()
                self.csv_handle.close()
                self.csv_handle = None


class IPCameraWorker:
    """Background reader for RTSP/HTTP/MJPEG streams; latest frame is thread-safe."""
    def __init__(self, url: str, engine: RoadGuardEngine):
        self.url = url
        self.engine = engine
        self.stop_event = threading.Event()
        self.thread = None
        self.lock = threading.Lock()
        self.latest_jpeg = None
        self.error = None
        self.connected = False

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self._run, daemon=True, name="roadguard-ip-camera")
        self.thread.start()

    def _run(self):
        cap = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 2)
        if not cap.isOpened():
            self.error = "Unable to open stream. Check the URL, credentials, network and camera stream path."
            self.engine.close()
            return
        self.connected = True
        failures = 0
        try:
            while not self.stop_event.is_set():
                ok, frame = cap.read()
                if not ok:
                    failures += 1
                    if failures > 30:
                        self.error = "Camera stopped sending frames or connection was lost."
                        break
                    time.sleep(0.1)
                    continue
                failures = 0
                processed = self.engine.process_frame(frame)
                ok, encoded = cv2.imencode(".jpg", processed, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
                if ok:
                    with self.lock:
                        self.latest_jpeg = encoded.tobytes()
        except Exception as exc:
            self.error = str(exc)
        finally:
            cap.release()
            self.connected = False
            self.engine.close()

    def get_frame(self):
        with self.lock:
            return self.latest_jpeg

    def stop(self):
        self.stop_event.set()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=3)
        self.engine.close()


# WebRTC video processor is imported only when the smartphone-camera mode is used.
def make_webrtc_processor(gps_state):
    from streamlit_webrtc import VideoProcessorBase
    import av

    class RoadGuardWebRTCProcessor(VideoProcessorBase):
        def __init__(self):
            self.engine = RoadGuardEngine(gps_state, source_name="Smartphone Camera")

        def recv(self, frame):
            image = frame.to_ndarray(format="bgr24")
            processed = self.engine.process_frame(image)
            return av.VideoFrame.from_ndarray(processed, format="bgr24")

        def stop(self):
            self.engine.close()

    return RoadGuardWebRTCProcessor
