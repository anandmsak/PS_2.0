from ultralytics import YOLO
import threading
import torch

print("🔵 Loading shared YOLO model...")

device = "cuda" if torch.cuda.is_available() else "cpu"
model = YOLO("yolov8n.pt")
model.to(device)

print(f"✅ YOLO loaded on {device.upper()}")

model_lock = threading.Lock()