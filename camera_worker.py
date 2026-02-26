import cv2
import math
import time
import numpy as np
import threading
import platform
from collections import defaultdict, deque
from shared_model import model, model_lock

# ===================== SHARED (used by app.py) =====================
camera_sri = {}           # cam_id -> [9] SRI 0..1
camera_top_hotspot = {}   # cam_id -> (segment_id, sri, label)
camera_frame = {}         # cam_id -> JPEG bytes


def clamp01(x: float) -> float:
    return max(0.0, min(1.0, float(x)))


def risk_label(sri: float) -> str:
    if sri < 0.30: return "SAFE"
    if sri < 0.55: return "CAUTION"
    if sri < 0.75: return "HIGH"
    return "CRITICAL"


def compression_index(points, dist_thresh=80):
    n = len(points)
    if n < 2:
        return 0.0, 0, 0
    total = n * (n - 1) // 2
    close = 0
    for i in range(n):
        x1, y1 = points[i]
        for j in range(i + 1, n):
            x2, y2 = points[j]
            if math.hypot(x1 - x2, y1 - y2) < dist_thresh:
                close += 1
    return close / total, close, total


def circular_std(angles):
    """Circular standard deviation for direction instability."""
    if not angles:
        return 0.0
    s = sum(math.sin(a) for a in angles) / len(angles)
    c = sum(math.cos(a) for a in angles) / len(angles)
    R = math.sqrt(s * s + c * c)
    R = max(1e-6, min(1.0, R))
    return math.sqrt(-2.0 * math.log(R))  # radians


class RunningStats:
    def __init__(self):
        self.n = 0
        self.mean = 0.0

    def update(self, x: float):
        self.n += 1
        self.mean += (x - self.mean) / self.n

    def value(self) -> float:
        return self.mean if self.n > 0 else 0.0


class CameraWorker(threading.Thread):
    def __init__(self, camera_id, source):
        super().__init__(daemon=True)
        self.camera_id = camera_id
        self.source = source
        self.cap = self._open_capture(source)

        self.track_history = defaultdict(lambda: deque(maxlen=12))
        self.last_seen = {}

    def _open_capture(self, src):
        """Smart capture opener - works for USB + Laptop + Phone + ESP32"""
        print(f"[{self.camera_id}] Opening capture → source: {src}")

        if isinstance(src, int):                    # Local camera (CAM1)
            if platform.system() == "Windows":
                cap = cv2.VideoCapture(src, cv2.CAP_DSHOW)
                print(f"[{self.camera_id}] → Using CAP_DSHOW (Windows local cam)")
            else:
                cap = cv2.VideoCapture(src)
                print(f"[{self.camera_id}] → Using default backend")
            
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)

        else:                                       # IP Cameras (CAM2 + CAM3)
            url = str(src)
            if "192.0.0.4" in url:                  # Phone IP Webcam
                base = url.split('?')[0]
                url = base + "?dummy=param.mjpg"
                print(f"[{self.camera_id}] → Phone detected, added ?dummy=param.mjpg")

            cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
            print(f"[{self.camera_id}] → Using CAP_FFMPEG for IP stream")

        # Common settings
        try:
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except:
            pass

        return cap
    
    
    def _reconnect(self):
        try:
            self.cap.release()
        except:
            pass
        time.sleep(0.3)
        self.cap = self._open_capture(self.source)

    def clean_old_tracks(self, now, max_age=5.0):
        dead = [tid for tid, t in list(self.last_seen.items()) if now - t > max_age]
        for tid in dead:
            self.track_history.pop(tid, None)
            self.last_seen.pop(tid, None)

    def run(self):
        print(f"🚀 {self.camera_id} — FAST MODE (time-based inference, no optical flow)")

        # ===================== PERFORMANCE (MAIN LAG FIX) =====================
        TARGET_W = 480          # 480 recommended; use 416 if still lag
        INFER_FPS = 3           # detections/sec. 2..4 is good
        JPG_QUALITY = 55        # lower = smoother stream
        STREAM_SLEEP = 0.01     # prevents 100% CPU
        MJPEG_RATE = 0.12       # effective max stream rate (~8 fps)

        # ===================== DETECTION/TRACK =====================
        CONF = 0.35
        SHOULDER_Y_RATIO = 0.30

        # ===================== SRI LOGIC =====================
        DIST_THRESH = 80
        SMOOTH_ALPHA = 0.30

        CALIB_SECONDS = 12.0
        MOTION_MULT = 1.8
        INSTAB_MULT = 1.8

        # This controls “SRI level”. Lower => higher SRI.
        SPEED_FOR_5 = 180.0

        prev_t = None
        prev_counts = [0] * 9
        sri_smooth = [0.0] * 9

        base_motion = [RunningStats() for _ in range(9)]
        base_instab = [RunningStats() for _ in range(9)]
        calibrated = False
        calib_start = time.time()

        last_boxes = None
        last_track_ids = None

        last_infer = 0.0
        infer_period = 1.0 / max(1e-6, float(INFER_FPS))

        last_encode = 0.0

        frame_count = 0

        while True:
            ok, frame = self.cap.read()
            if not ok or frame is None:
                print(f"⚠️ {self.camera_id}: frame read failed, reconnecting...")
                self._reconnect()
                continue

            now = time.time()

            # Reduce delay lag (IP cams). Safe even for USB.
            try:
                self.cap.grab()
            except:
                pass

            # Resize early (big speed win)
            h0, w0 = frame.shape[:2]
            if w0 > TARGET_W:
                scale = TARGET_W / float(w0)
                frame = cv2.resize(frame, (TARGET_W, int(h0 * scale)))
            h, w = frame.shape[:2]

            # ===================== TIME-BASED INFERENCE =====================
            do_detect = (now - last_infer) >= infer_period

            boxes = None
            track_ids = None

            if do_detect:
                last_infer = now
                with model_lock:
                    results = model.track(
                        frame,
                        persist=True,
                        tracker="bytetrack.yaml",
                        conf=CONF,
                        imgsz=640,
                        iou=0.45,
                        verbose=False
                    )

                if results and results[0].boxes is not None and len(results[0].boxes) > 0:
                    boxes = results[0].boxes
                    track_ids = boxes.id.int().cpu().tolist() if boxes.id is not None else [-1] * len(boxes)
                    last_boxes = boxes
                    last_track_ids = track_ids
                else:
                    last_boxes = None
                    last_track_ids = None
            else:
                boxes = last_boxes
                track_ids = last_track_ids

            # ===================== SEGMENTS =====================
            seg_points = [[] for _ in range(9)]
            seg_count = [0] * 9
            seg_vel = [[] for _ in range(9)]
            seg_turn = [[] for _ in range(9)]

            if boxes is not None and len(boxes) > 0:
                for i, box in enumerate(boxes):
                    # person only
                    try:
                        if int(box.cls[0]) != 0:
                            continue
                    except:
                        continue

                    tid = None
                    if track_ids is not None and i < len(track_ids) and track_ids[i] != -1:
                        tid = int(track_ids[i])

                    x1, y1, x2, y2 = map(int, box.xyxy[0])
                    sx = (x1 + x2) // 2
                    sy = int(y1 + SHOULDER_Y_RATIO * (y2 - y1))

                    sx = max(0, min(w - 1, sx))
                    sy = max(0, min(h - 1, sy))

                    seg_x = min(2, sx // (w // 3))
                    seg_y = min(2, sy // (h // 3))
                    idx = int(seg_y * 3 + seg_x)

                    seg_count[idx] += 1
                    seg_points[idx].append((sx, sy))

                    # draw lightweight overlay
                    cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 255, 255), 2)
                    cv2.circle(frame, (sx, sy), 4, (255, 0, 255), -1)

                    if tid is not None:
                        self.track_history[tid].append((now, sx, sy))
                        self.last_seen[tid] = now
                        hist = self.track_history[tid]

                        # velocity (last 2)
                        if len(hist) >= 2:
                            t1, xh1, yh1 = hist[-2]
                            t2, xh2, yh2 = hist[-1]
                            dtv = max(1e-3, t2 - t1)
                            vx = (xh2 - xh1) / dtv
                            vy = (yh2 - yh1) / dtv
                            seg_vel[idx].append((vx, vy))

                        # turning (last 3)
                        if len(hist) >= 3:
                            _, x0, y0 = hist[-3]
                            _, x1h, y1h = hist[-2]
                            _, x2h, y2h = hist[-1]
                            a1 = math.atan2((y1h - y0), (x1h - x0))
                            a2 = math.atan2((y2h - y1h), (x2h - x1h))
                            da = abs((a2 - a1 + math.pi) % (2 * math.pi) - math.pi)
                            seg_turn[idx].append(da)

            if frame_count % 30 == 0:
                self.clean_old_tracks(now)

            # ===================== GROWTH =====================
            dt = max(1e-3, now - prev_t) if prev_t else 0.0
            seg_growth = [(seg_count[i] - prev_counts[i]) / dt for i in range(9)] if prev_t else [0.0] * 9
            prev_t = now
            prev_counts = seg_count[:]

            # ===================== MOTION + INSTABILITY =====================
            seg_motion = [0.0] * 9
            seg_instab = [0.0] * 9

            for i in range(9):
                if seg_vel[i]:
                    speeds = [math.hypot(vx, vy) for (vx, vy) in seg_vel[i]]
                    mean_speed = float(np.mean(speeds))  # px/sec

                    # map speed to 0..5
                    seg_motion[i] = min(5.0, (mean_speed / SPEED_FOR_5) * 5.0)

                    angles = [math.atan2(vy, vx) for (vx, vy) in seg_vel[i] if abs(vx) + abs(vy) > 1e-3]
                    dir_std = min(math.pi, circular_std(angles))
                    dir_instab = (dir_std / math.pi) * 5.0

                    if seg_turn[i]:
                        mean_turn = float(np.mean(seg_turn[i]))
                        turn_instab = min(5.0, (mean_turn / math.pi) * 8.0)
                    else:
                        turn_instab = 0.0

                    seg_instab[i] = min(5.0, 0.7 * dir_instab + 0.6 * turn_instab)

            # ===================== CALIBRATION =====================
            if not calibrated:
                for i in range(9):
                    base_motion[i].update(seg_motion[i])
                    base_instab[i].update(seg_instab[i])
                if time.time() - calib_start >= CALIB_SECONDS:
                    calibrated = True

            # ===================== SRI =====================
            seg_sri = [0.0] * 9
            for i in range(9):
                ci, _, _ = compression_index(seg_points[i], DIST_THRESH)

                motion_eff = seg_motion[i]
                instab_eff = seg_instab[i]

                # baseline damping
                if calibrated:
                    bm = max(1e-6, base_motion[i].value())
                    bi = max(1e-6, base_instab[i].value())
                    if (seg_motion[i] / bm) < MOTION_MULT:
                        motion_eff *= 0.65
                    if (seg_instab[i] / bi) < INSTAB_MULT:
                        instab_eff *= 0.65

                sri_raw = (
                    0.50 * clamp01(ci) +
                    0.25 * clamp01(motion_eff / 5.0) +
                    0.15 * clamp01(instab_eff / 5.0) +
                    0.10 * clamp01(abs(seg_growth[i]) / 3.0)
                )

                sri_smooth[i] = (1.0 - SMOOTH_ALPHA) * sri_smooth[i] + SMOOTH_ALPHA * sri_raw
                seg_sri[i] = sri_smooth[i]

            camera_sri[self.camera_id] = [round(float(s), 3) for s in seg_sri]
            top_idx = int(np.argmax(seg_sri))
            top_val = float(seg_sri[top_idx])
            camera_top_hotspot[self.camera_id] = (top_idx + 1, round(top_val, 3), risk_label(top_val))

            # ===================== MJPEG ENCODE THROTTLE =====================
            if (now - last_encode) >= MJPEG_RATE:
                last_encode = now
                ok2, buffer = cv2.imencode(
                    ".jpg", frame,
                    [int(cv2.IMWRITE_JPEG_QUALITY), int(JPG_QUALITY)]
                )
                if ok2:
                    camera_frame[self.camera_id] = buffer.tobytes()

            frame_count += 1
            time.sleep(STREAM_SLEEP)