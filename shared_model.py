from ultralytics import YOLO
import threading
import torch
import os

print("🔵 Loading shared YOLO model...")

# ===================== DEVICE =====================
device = "cuda" if torch.cuda.is_available() else "cpu"

# ===================== MODEL PATH =====================
MODEL_PATH = os.getenv("YOLO_MODEL_PATH", "yolov8n.pt")

if not os.path.exists(MODEL_PATH):
    raise FileNotFoundError(f"YOLO model not found: {MODEL_PATH}")

# ===================== LOAD MODEL =====================
model = YOLO(MODEL_PATH)

# Move to device
model.to(device)

# ===================== OPTIMIZATIONS =====================
try:
    model.fuse()  # fuse Conv + BN (speed boost)
except:
    pass

# Use half precision if GPU
if device == "cuda":
    try:
        model.model.half()
        print("⚡ Using FP16 (half precision)")
    except:
        pass

# ===================== WARMUP =====================
try:
    import numpy as np
    dummy = np.zeros((640, 640, 3), dtype=np.uint8)
    model(dummy, verbose=False)
    print("🔥 YOLO warmup complete")
except:
    print("⚠️ Warmup skipped")

print(f"✅ YOLO loaded on {device.upper()}")

# ===================== THREAD SAFETY =====================
model_lock = threading.Lock()