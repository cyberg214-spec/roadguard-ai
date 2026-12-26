from pathlib import Path
from ultralytics import YOLO

def main():
    model_path = Path("models/road_damage.pt")
    dataset_yaml = Path("data/rdd2022_yolo/data.yaml")

    if not model_path.exists():
        raise FileNotFoundError(f"Model not found: {model_path}")

    if not dataset_yaml.exists():
        raise FileNotFoundError(f"Dataset YAML not found: {dataset_yaml}")

    print("Loading your existing ROADGUARD AI model...")
    model = YOLO(str(model_path))

    print("\nStarting fine-tuning on RDD2022 India...")
    print("Original model will remain unchanged.")

    results = model.train(
        data=str(dataset_yaml),
        epochs=50,
        imgsz=640,
        batch=8,
        device=0,
        workers=2,
        patience=15,
        cache=False,
        amp=True,
        project="runs/rdd2022",
        name="road_damage_rdd2022_v1",
        exist_ok=False,
        seed=42,
        plots=True
    )

    print("\n========== TRAINING FINISHED ==========")
    print("Training results:", results.save_dir)
    print("Best model:", Path(results.save_dir) / "weights" / "best.pt")
    print("Last model:", Path(results.save_dir) / "weights" / "last.pt")

if __name__ == "__main__":
    main()
