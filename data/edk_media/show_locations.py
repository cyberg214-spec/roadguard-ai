import pandas as pd

df = pd.read_csv("data/edk_media/edk_india_with_images.csv")

print("\n========== ALL 25 CANDIDATE LOCATIONS ==========")

for _, row in df.iterrows():
    print(
        f"ID: {row['id']} | "
        f"Latitude: {row['latitude']} | "
        f"Longitude: {row['longitude']} | "
        f"Image: {row['media_url']}"
    )
