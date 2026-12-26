@'
# 🚧 ROADGUARD AI — Smart Road Damage Detection & Navigation

AI-powered dashcam that detects potholes and road cracks, warns the driver, maps hazards, and shares them with other drivers.

## Features
- YOLOv8 road damage detection on GPU (CUDA)
- Live IP camera / smartphone camera dashcam
- Google Maps-style dark Leaflet map with route planner
- Severity scoring, maintenance priority reports
- Driver network (crowdsourced hazards)
- Login + role-based dashboard (driver / admin)

## Setup
```bash
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
