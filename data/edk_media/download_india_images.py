import pandas as pd
import urllib.request
from pathlib import Path

csv_path = Path("data/edk_media/edk_pothole_media.csv")
output_dir = Path("data/edk_media/india_images")
output_dir.mkdir(parents=True, exist_ok=True)

df = pd.read_csv(csv_path)

# Candidate records located in India
india_ids = [
    "905705247125130",
    "1509528379588861",
    "242758741926672",
    "4872374652-1",
    "1847665305689557",
    "712309297627684",
    "597430852455456",
]

manifest = []

for record_id in india_ids:
    row = df[df["id"].astype(str) == record_id]

    if row.empty:
        print(f"NOT FOUND: {record_id}")
        continue

    row = row.iloc[0]
    url = str(row["media_url"])

    print(f"\nDownloading: {record_id}")

    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "ROADGUARD-AI/1.0"}
        )

        with urllib.request.urlopen(req, timeout=30) as response:
            content_type = response.headers.get("Content-Type", "")
            image_data = response.read(10 * 1024 * 1024 + 1)

        if not content_type.lower().startswith("image/"):
            print("SKIPPED: URL did not return an image")
            continue

        if len(image_data) > 10 * 1024 * 1024:
            print("SKIPPED: Image exceeds 10 MB")
            continue

        extension = ".jpg"
        filename = f"{record_id}{extension}"
        image_path = output_dir / filename
        image_path.write_bytes(image_data)

        manifest.append({
            "id": record_id,
            "latitude": row["latitude"],
            "longitude": row["longitude"],
            "media_url": url,
            "attribution": row.get("attribution", ""),
            "source": row.get("source", ""),
            "local_image": str(image_path),
        })

        print(f"SUCCESS: {filename}")

    except Exception as e:
        print(f"FAILED: {e}")

pd.DataFrame(manifest).to_csv(
    output_dir / "india_image_manifest.csv",
    index=False
)

print("\n========== DOWNLOAD REPORT ==========")
print("Successfully downloaded:", len(manifest), "of", len(india_ids))
print("Folder:", output_dir)
print("Manifest: india_image_manifest.csv")
