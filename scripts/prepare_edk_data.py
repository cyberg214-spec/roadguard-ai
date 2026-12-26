from pathlib import Path
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent.parent

INPUT = BASE_DIR / "data" / "real_gps" / "edk_potholes.csv"
OUTPUT = BASE_DIR / "outputs" / "hazards_edk_india.csv"

df = pd.read_csv(INPUT)

# Validate coordinates
df["latitude"] = pd.to_numeric(df["latitude"], errors="coerce")
df["longitude"] = pd.to_numeric(df["longitude"], errors="coerce")

df = df.dropna(subset=["latitude", "longitude"])

# Approximate India geographic boundaries
india = df[
    df["latitude"].between(6.0, 37.5) &
    df["longitude"].between(68.0, 97.5)
].copy()

if india.empty:
    raise ValueError("No valid India records found in the dataset.")

# Convert to existing ROADGUARD CSV structure
india["hazard_id"] = india["id"].astype(str)
india["damage_type"] = "Pothole"

# Unknown means the source does not provide verified severity
india["severity"] = "UNKNOWN"
india["severity_score"] = 0.0
india["confidence"] = None

india["source"] = "EDK Global Potholes Dataset"
india["region"] = india["region"].fillna("Unknown")

columns = [
    "hazard_id",
    "damage_type",
    "severity",
    "severity_score",
    "confidence",
    "latitude",
    "longitude",
    "source",
    "region"
]

OUTPUT.parent.mkdir(parents=True, exist_ok=True)

india[columns].to_csv(OUTPUT, index=False)

print("ROADGUARD GPS DATA READY")
print("------------------------")
print("Total global records:", len(df))
print("India records:", len(india))
print("Saved:", OUTPUT)