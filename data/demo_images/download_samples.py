import urllib.request
from pathlib import Path

folder = Path("data/demo_images")
folder.mkdir(parents=True, exist_ok=True)

images = {
    "pothole.jpg": "https://upload.wikimedia.org/wikipedia/commons/8/8b/Pothole.jpg",
}

for filename, url in images.items():
    try:
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "ROADGUARD-AI-Hackathon/1.0"}
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            data = response.read()

        if not data.startswith(b"\xff\xd8"):
            print(f"Not a JPEG image: {filename}")
            continue

        (folder / filename).write_bytes(data)
        print(f"Downloaded: {filename}")

    except Exception as error:
        print(f"Failed: {filename} — {error}")
