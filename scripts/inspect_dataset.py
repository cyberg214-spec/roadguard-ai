import pandas as pd

file = "data/real_gps/edk_potholes.csv"

df = pd.read_csv(file)

print("\nDATASET COLUMNS:")
print(df.columns.tolist())

print("\nFIRST 10 RECORDS:")
print(df.head(10).to_string())

print("\nTOTAL RECORDS:", len(df))

print("\nREGIONS:")
if "region" in df.columns:
    print(df["region"].value_counts().head(20))

print("\nCOORDINATE SUMMARY:")
print(df[["latitude", "longitude"]].describe())

# India approximate bounding box
india = df[
    df["latitude"].between(6.0, 37.5) &
    df["longitude"].between(68.0, 97.5)
]

print("\nRECORDS WITHIN INDIA BOUNDING BOX:", len(india))

# Jaipur approximate bounding box
jaipur = df[
    df["latitude"].between(26.7, 27.2) &
    df["longitude"].between(75.5, 76.0)
]

print("\nRECORDS AROUND JAIPUR:", len(jaipur))