import cv2
import math
import time
import numpy as np
import threading
from collections import defaultdict, deque
from shared_model import model, model_lock

# ===================== SHARED =====================
camera_sri = {}
camera_top_hotspot = {}
camera_frame = {}

def clamp01(x): return max(0.0, min(1.0, x))

def risk_label(sri):
    if sri < 0.30: return "SAFE"
    elif sri < 0.55: return "CAUTION"
    elif sri < 0.75: return "HIGH"
    return "CRITICAL"

def compression_index(points, dist_thresh=80):
    n = len(points)
    if n < 2: return 0.0, 0, 0
    total = n * (n - 1) // 2
    close = sum(
        1 for i in range(n) for j in range(i+1, n)
        if math.hypot(points[i][0]-points[j][0], points[i][1]-points[j][1]) < dist_thresh
    )
    return close / total, close, total

class RunningStats:
    def __init__(self):
        self.n = self.mean = 0.0
    def update(self, x):
        self.n += 1
        self.mean += (x - self.mean) / self.n
    def value(self): return self.mean if self.n > 0 else 0.0

class CameraWorker(threading.Thread):
    def __init__(self, camera_id, source):
        super().__init__(daemon=True)
        self.camera_id = camera_id
        self.source = source
        self.cap = cv2.VideoCapture(source)
        self.track_history = defaultdict(lambda: deque(maxlen=10))
        self.last_seen = {}

    def clean_old_tracks(self, now, max_age=5.0):
        to_del = [tid for tid, t in list(self.last_seen.items()) if now - t > max_age]
        for tid in to_del:
            self.track_history.pop(tid, None)
            self.last_seen.pop(tid, None)

    def run(self):
        print(f"🚀 {self.camera_id} ELITE MODE — Track Velocity + Circular Instability")

        CONF = 0.35
        DIST_THRESH = 80
        SHOULDER_Y_RATIO = 0.30
        SMOOTH_ALPHA = 0.35
        CALIB_SECONDS = 12.0
        MOTION_MULT = INSTAB_MULT = 1.8

        prev_t = None
        prev_counts = [0]*9
        sri_smooth = [0.0]*9
        base_motion = [RunningStats() for _ in range(9)]
        base_instab = [RunningStats() for _ in range(9)]
        calibrated = False
        calib_start = time.time()

        frame_count = 0

        # ===================== PERFORMANCE =====================
        DETECT_EVERY_N = 2
        TARGET_W = 640
        JPG_QUALITY = 65

        last_boxes = None
        last_track_ids = None

        def circular_std(angles):
            if not angles: return 0.0
            s = sum(math.sin(a) for a in angles) / len(angles)
            c = sum(math.cos(a) for a in angles) / len(angles)
            R = math.sqrt(s*s + c*c)
            R = max(1e-6, min(1.0, R))
            return math.sqrt(-2.0 * math.log(R))

        while True:
            ret, frame = self.cap.read()
            if not ret:
                print(f"⚠️ Reconnecting {self.camera_id}...")
                self.cap = cv2.VideoCapture(self.source)
                time.sleep(0.5)
                continue

            # Early resize for speed
            h0, w0 = frame.shape[:2]
            if w0 > TARGET_W:
                scale = TARGET_W / w0
                frame = cv2.resize(frame, (TARGET_W, int(h0 * scale)))
            h, w = frame.shape[:2]

            now = time.time()

            # ===================== TRACKING =====================
            do_detect = (frame_count % DETECT_EVERY_N == 0)
            boxes = None
            track_ids = None

            if do_detect:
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
                    track_ids = boxes.id.int().cpu().tolist() if boxes.id is not None else [-1]*len(boxes)
                    last_boxes = boxes
                    last_track_ids = track_ids
                else:
                    last_boxes = None
                    last_track_ids = None
            else:
                boxes = last_boxes
                track_ids = last_track_ids

            seg_points = [[] for _ in range(9)]
            seg_count = [0]*9
            seg_vel = [[] for _ in range(9)]
            seg_turn = [[] for _ in range(9)]

            if boxes is not None and len(boxes) > 0:
                for i, box in enumerate(boxes):
                    if int(box.cls[0]) != 0: continue

                    tid = track_ids[i] if (track_ids is not None and track_ids[i] != -1) else None

                    x1, y1, x2, y2 = map(int, box.xyxy[0])
                    sx = (x1 + x2) // 2
                    sy = int(y1 + SHOULDER_Y_RATIO * (y2 - y1))
                    idx = (sy // (h // 3)) * 3 + (sx // (w // 3))
                    idx = max(0, min(8, idx))

                    seg_count[idx] += 1
                    seg_points[idx].append((sx, sy))

                    cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 255, 255), 2)
                    cv2.circle(frame, (sx, sy), 5, (255, 0, 255), -1)

                    if tid is not None:
                        cv2.putText(frame, f"ID{tid}", (x1, y1-10),
                                    cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 255, 0), 2)

                        self.track_history[tid].append((now, sx, sy))
                        self.last_seen[tid] = now

                        hist = self.track_history[tid]

                        if len(hist) >= 2:
                            t1, x1h, y1h = hist[-2]
                            t2, x2h, y2h = hist[-1]
                            dtv = max(1e-3, t2 - t1)
                            vx = (x2h - x1h) / dtv
                            vy = (y2h - y1h) / dtv
                            seg_vel[idx].append((vx, vy))

                        if len(hist) >= 3:
                            t0, x0h, y0h = hist[-3]
                            t1, x1h, y1h = hist[-2]
                            t2, x2h, y2h = hist[-1]
                            v1x = x1h - x0h
                            v1y = y1h - y0h
                            v2x = x2h - x1h
                            v2y = y2h - y1h
                            a1 = math.atan2(v1y, v1x)
                            a2 = math.atan2(v2y, v2x)
                            da = abs((a2 - a1 + math.pi) % (2 * math.pi) - math.pi)
                            seg_turn[idx].append(da)

            if frame_count % 30 == 0:
                self.clean_old_tracks(now)

            # ===================== SRI =====================
            dt = max(1e-3, now - prev_t) if prev_t else 0
            seg_growth = [(seg_count[i] - prev_counts[i]) / dt for i in range(9)] if prev_t else [0]*9
            prev_t = now
            prev_counts = seg_count[:]

            seg_motion = [0.0]*9
            seg_instab = [0.0]*9

            for i in range(9):
                if seg_vel[i]:
                    speeds = [math.hypot(vx, vy) for vx, vy in seg_vel[i]]
                    seg_motion[i] = min(5.0, float(np.mean(speeds)) / 50.0)

                    angles = [math.atan2(vy, vx) for vx, vy in seg_vel[i] if abs(vx) + abs(vy) > 1e-3]
                    dir_std = min(math.pi, circular_std(angles))
                    dir_instab = (dir_std / math.pi) * 5.0

                    turn_instab = 0.0
                    if seg_turn[i]:
                        mean_turn = float(np.mean(seg_turn[i]))
                        turn_instab = min(5.0, (mean_turn / math.pi) * 8.0)

                    seg_instab[i] = min(5.0, 0.6 * dir_instab + 0.4 * turn_instab)

            if not calibrated:
                for i in range(9):
                    base_motion[i].update(seg_motion[i])
                    base_instab[i].update(seg_instab[i])
                if time.time() - calib_start >= CALIB_SECONDS:
                    calibrated = True

            seg_sri = [0.0]*9
            for i in range(9):
                ci, _, _ = compression_index(seg_points[i], DIST_THRESH)
                motion_eff = seg_motion[i]
                instab_eff = seg_instab[i]

                if calibrated:
                    bm = max(1e-6, base_motion[i].value())
                    bi = max(1e-6, base_instab[i].value())
                    if seg_motion[i] / bm < MOTION_MULT: motion_eff *= 0.65
                    if seg_instab[i] / bi < INSTAB_MULT: instab_eff *= 0.65

                sri_raw = (
                    0.5 * clamp01(ci) +
                    0.25 * clamp01(motion_eff / 5) +
                    0.15 * clamp01(instab_eff / 5) +
                    0.1 * clamp01(abs(seg_growth[i]) / 3)
                )

                sri_smooth[i] = (1 - SMOOTH_ALPHA) * sri_smooth[i] + SMOOTH_ALPHA * sri_raw
                seg_sri[i] = sri_smooth[i]

            camera_sri[self.camera_id] = [round(s, 3) for s in seg_sri]
            top_idx = int(np.argmax(seg_sri))
            camera_top_hotspot[self.camera_id] = (top_idx + 1, round(seg_sri[top_idx], 3), risk_label(seg_sri[top_idx]))

            ret, buffer = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), JPG_QUALITY])
            camera_frame[self.camera_id] = buffer.tobytes()

            frame_count += 1
            time.sleep(0.035)

# Helper function for circular std
def circular_std(angles):
    if not angles: return 0.0
    s = sum(math.sin(a) for a in angles) / len(angles)
    c = sum(math.cos(a) for a in angles) / len(angles)
    R = math.sqrt(s*s + c*c)
    R = max(1e-6, min(1.0, R))
    return math.sqrt(-2.0 * math.log(R))