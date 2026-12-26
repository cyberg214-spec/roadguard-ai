from pathlib import Path
from collections import Counter
import xml.etree.ElementTree as ET
import random
import os
import shutil

ROOT = Path("data/real_images/RDD2022_India")
OUTPUT = Path("data/rdd2022_yolo")

CLASS_MAP = {
    "D00": 0,
    "D10": 1,
    "D20": 2,
    "D40": 3,
}

random.seed(42)

if OUTPUT.exists() and any(OUTPUT.iterdir()):
    raise SystemExit(
        f"Output folder already contains files: {OUTPUT}\n"
        "Stopping to avoid overwriting existing data."
    )

image_dir = ROOT / "train/images"
xml_dir = ROOT / "train/annotations/xmls"

if not image_dir.exists() or not xml_dir.exists():
    raise SystemExit("RDD2022 India training folders were not found.")

records = []
excluded = 0
invalid = 0
negative = 0
class_counts = Counter()

print("Reading XML annotations...")

for xml_file in sorted(xml_dir.glob("*.xml")):
    try:
        root = ET.parse(xml_file).getroot()

        filename = root.findtext("filename") or (xml_file.stem + ".jpg")
        image_path = image_dir / Path(filename).name

        if not image_path.is_file():
            invalid += 1
            continue

        objects = root.findall("object")
        labels = []

        for obj in objects:
            name = (obj.findtext("name") or "").strip()

            if name not in CLASS_MAP:
                continue

            box = obj.find("bndbox")
            size = root.find("size")

            if box is None or size is None:
                continue

            try:
                width = float(size.findtext("width"))
                height = float(size.findtext("height"))

                xmin = float(box.findtext("xmin"))
                ymin = float(box.findtext("ymin"))
                xmax = float(box.findtext("xmax"))
                ymax = float(box.findtext("ymax"))

                if width <= 0 or height <= 0:
                    continue

                xmin = max(0, min(xmin, width))
                xmax = max(0, min(xmax, width))
                ymin = max(0, min(ymin, height))
                ymax = max(0, min(ymax, height))

                if xmax <= xmin or ymax <= ymin:
                    continue

                x_center = ((xmin + xmax) / 2) / width
                y_center = ((ymin + ymax) / 2) / height
                box_width = (xmax - xmin) / width
                box_height = (ymax - ymin) / height

                class_id = CLASS_MAP[name]

                labels.append(
                    f"{class_id} {x_center:.6f} {y_center:.6f} "
                    f"{box_width:.6f} {box_height:.6f}"
                )

                class_counts[name] += 1

            except (ValueError, TypeError):
                continue

        # Keep genuine empty images as negative examples.
        if len(objects) == 0:
            negative += 1
            records.append((image_path, []))

        # Keep images containing at least one supported annotation.
        elif labels:
            records.append((image_path, labels))

        # Exclude images containing only unsupported classes.
        else:
            excluded += 1

    except ET.ParseError:
        invalid += 1

if not records:
    raise SystemExit("No usable images found. Conversion stopped.")

random.shuffle(records)

split = int(len(records) * 0.80)
train_records = records[:split]
val_records = records[split:]

print("\nPreparing YOLO folders...")

for split_name, split_records in [
    ("train", train_records),
    ("val", val_records),
]:
    image_out = OUTPUT / "images" / split_name
    label_out = OUTPUT / "labels" / split_name

    image_out.mkdir(parents=True, exist_ok=True)
    label_out.mkdir(parents=True, exist_ok=True)

    for image_path, labels in split_records:
        destination = image_out / image_path.name

        try:
            os.link(image_path.resolve(), destination)
        except OSError:
            shutil.copy2(image_path, destination)

        label_file = label_out / f"{image_path.stem}.txt"
        label_file.write_text(
            "\n".join(labels),
            encoding="utf-8"
        )

# Write YOLO dataset configuration.
yaml_text = f"""path: {OUTPUT.resolve().as_posix()}
train: images/train
val: images/val

names:
  0: D00-LongitudinalCrack
  1: D10-TransverseCrack
  2: D20-AlligatorCrack
  3: D40-Pothole
"""

(OUTPUT / "data.yaml").write_text(yaml_text, encoding="utf-8")

print("\n========== CONVERSION COMPLETE ==========")
print("Training images:", len(train_records))
print("Validation images:", len(val_records))
print("Total usable images:", len(records))
print("Genuine negative images:", negative)
print("Images excluded (unsupported only):", excluded)
print("Invalid XML/images:", invalid)

print("\nConverted annotation counts:")
for name in CLASS_MAP:
    print(f"{name}: {class_counts[name]}")

print("\nDataset YAML:", OUTPUT / "data.yaml")
print("Original dataset and model were not modified.")
