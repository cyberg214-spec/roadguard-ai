from ultralytics import YOLO

def main():
    data = "data/rdd2022_yolo/data.yaml"

    models = {
        "ORIGINAL": "models/road_damage.pt",
        "TRAINED": "runs/detect/runs/rdd2022/road_damage_rdd2022_v1/weights/best.pt"
    }

    for name, path in models.items():
        print("\n" + "=" * 55)
        print("EVALUATING:", name)
        print("=" * 55)

        model = YOLO(path)

        metrics = model.val(
            data=data,
            imgsz=640,
            batch=8,
            device=0,
            workers=0,
            plots=True,
            project="runs/model_comparison",
            name=name.lower(),
            exist_ok=True
        )

        print("\nRESULT:", name)
        print("mAP50:", metrics.box.map50)
        print("mAP50-95:", metrics.box.map)
        print("Precision:", metrics.box.mp)
        print("Recall:", metrics.box.mr)

    print("\nCOMPARISON COMPLETE")

if __name__ == "__main__":
    main()
