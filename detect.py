
from ultralytics import YOLO
import torch
import os

print("ROADGUARD AI - INITIALIZING")

# Check GPU
print("CUDA:", torch.cuda.is_available())

if torch.cuda.is_available():
    print("GPU:", torch.cuda.get_device_name(0))

# Load road damage model
model = YOLO("models/road_damage.pt")

print("\nModel loaded successfully!")

# Run detection
results = model.predict(
    source="data/india_test_image.jpg",
    imgsz=640,
    conf=0.25,
    device=0,
    save=True,
    project="outputs",
    name="first_detection",
    exist_ok=True
)

# Display results
total = 0

print("\nROAD DAMAGE REPORT")
print("-" * 40)

for result in results:

    for box in result.boxes:

        class_id = int(box.cls[0])
        confidence = float(box.conf[0])

        class_name = result.names[class_id]

        total += 1

        print(
            f"Damage: {class_name} | "
            f"Confidence: {confidence:.2%}"
        )

print("-" * 40)
print("Total detected hazards:", total)

print("\nDetection completed!")
print("Check outputs/first_detection/")
