import pandas as pd

df = pd.read_csv("data/edk_media/edk_pothole_media.csv")

# Approximate geographical bounds of India
india = df[
    df["latitude"].between(6.5, 35.7)
    & df["longitude"].between(68.0, 97.5)
].copy()

# Keep records that have an image URL
with_images = india[
    india["media_url"].notna()
    & (india["media_url"].astype(str).str.strip() != "")
].copy()

print("\n========== EDK INDIA IMAGE REPORT ==========")
print("Total dataset records:", len(df))
print("Records inside India's approximate bounds:", len(india))
print("Records with image URLs:", len(with_images))

print("\n========== SAMPLE RECORDS ==========")
print(
    with_images[
        ["id", "image_id", "latitude", "longitude", "media_url", "source"]
    ].head(10).to_string(index=False)
)

with_images.to_csv(
    "data/edk_media/edk_india_with_images.csv",
    index=False
)

print("\nSaved: data/edk_media/edk_india_with_images.csv")
