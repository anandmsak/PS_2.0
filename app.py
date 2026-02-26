from flask import Flask, render_template, Response, jsonify, request, session, redirect
from dotenv import load_dotenv
import os, time, requests, csv, threading, json

import cv2
import numpy as np

from camera_worker import CameraWorker, camera_sri, camera_top_hotspot, camera_frame
from alert_manager import add_alert

load_dotenv()
app = Flask(__name__)
app.secret_key = "prism2026"

# ===================== USERS =====================
USERS = {
    "authority": {"password": "admin123", "role": "authority"},
    "user": {"password": "1234", "role": "user"}
}

# ===================== CAMERAS =====================
# ===================== CAMERAS =====================
'''
cameras = [
    {"id": "CAM1", "source": 1},                                      # USB cam - unchanged
    {"id": "CAM2", "source": "http://10.247.91.240/stream"},         # ESP32 - unchanged
    {"id": "CAM3", "source": "http://10.247.91.83:8080/video?dummy=param.mjpg"}  # ← PHONE FIXED http://192.0.0.4:8080/video?dummy=param.mjpg
]
'''
# ===================== CAMERAS =====================
# ===================== CAMERAS =====================
cameras = [
    {"id": "CAM1", "source": 1},                                      # Laptop/USB
    {"id": "CAM2", "source": "http://10.247.91.240:81/stream"},           # ESP32 (new IP) http://10.247.91.240/stream
    {"id": "CAM3", "source": "http://192.0.0.4:8080/video"}        # Phone (new IP) http://192.0.0.4:8080/  http://172.4.1.72:8080
]

workers = []
for cam in cameras:
    w = CameraWorker(cam["id"], cam["source"])
    w.start()
    workers.append(w)

# ===================== SEGMENT LABELS =====================
segment_labels_path = "segment_labels.json"
if os.path.exists(segment_labels_path):
    with open(segment_labels_path, "r") as f:
        segment_labels = json.load(f)
else:
    segment_labels = {}

# ===================== TELEGRAM =====================
def send_telegram(msg):
    try:
        requests.post(
            f"https://api.telegram.org/bot{os.getenv('BOT_TOKEN')}/sendMessage",
            data={"chat_id": os.getenv('CHAT_ID'), "text": msg, "parse_mode": "Markdown"}
        )
    except: pass

# ===================== AUTO ALERT =====================
def auto_alert_loop():
    print("[AUTO ALERT] Background checker started")
    while True:
        time.sleep(10)
        for cam_id, sri_list in list(camera_sri.items()):
            should_send, alert_info = add_alert(cam_id, sri_list)
            if should_send:
                top_seg = camera_top_hotspot.get(cam_id, (1, 0, "SAFE"))[0]
                location = segment_labels.get(cam_id, {}).get(str(top_seg), "Unknown")
                msg = f"""
🚨 AUTO ALERT — {alert_info['level']} CROWD DETECTED 🚨

📍 Camera: {cam_id} | Location: {location}
🕒 Time: {alert_info['timestamp']}
🔢 Max SRI: {alert_info['sri_max']}
⚡ Action: {alert_info['action']}
                """.strip()
                send_telegram(msg)
                with open("alerts_log.csv", "a", newline="") as f:
                    csv.writer(f).writerow([alert_info['timestamp'], cam_id, f"AUTO {alert_info['level']}"])

threading.Thread(target=auto_alert_loop, daemon=True).start()

# ===================== ROUTES =====================
@app.route("/", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username")
        password = request.form.get("password")
        user = USERS.get(username)
        if user and user["password"] == password:
            session["role"] = user["role"]
            if user["role"] == "authority":
                return redirect("/authority")
            else:
                return redirect("/user")
    return render_template("login.html")

@app.route("/authority")
def authority():
    return render_template("dashboard.html", cameras=cameras)  # Use advanced dashboard

@app.route("/user")
def user():
    return render_template("user_dashboard.html")

@app.route("/search")
def search():
    location = request.args.get("location", "Unknown")
    all_sri = [max(sris) for sris in camera_sri.values() if sris]
    max_sri = max(all_sri) if all_sri else 0
    risk = "LOW" if max_sri < 0.3 else "MEDIUM" if max_sri < 0.55 else "HIGH"
    return render_template("search_result.html", location=location, risk=risk)

@app.route("/segments")
def segments():
    return render_template("segments.html", cameras=cameras)

@app.route("/settings", methods=["GET", "POST"])
def settings():
    if session.get("role") != "authority":
        return redirect("/")
    if request.method == "POST":
        # Save to .env (placeholder)
        pass
    return render_template("settings.html", bot_token=os.getenv('BOT_TOKEN', ""), chat_id=os.getenv('CHAT_ID', ""))

@app.route("/alerts")
def alerts():
    return render_template("alerts.html")

@app.route("/logs")
def logs():
    return render_template("logs.html")

@app.route("/logout")
def logout():
    session.clear()
    return redirect("/")

@app.route("/video/<cam_id>")
def video(cam_id):
    def gen():
        while True:
            if cam_id in camera_frame:
                yield (b'--frame\r\nContent-Type: image/jpeg\r\n\r\n' + camera_frame[cam_id] + b'\r\n')
            time.sleep(0.1)
    return Response(gen(), mimetype='multipart/x-mixed-replace; boundary=frame')

@app.route("/api/status")
def api_status():
    data = {}
    for cam_id in [c['id'] for c in cameras]:
        sris = camera_sri.get(cam_id, [0]*9)
        top = camera_top_hotspot.get(cam_id, (1, 0, "SAFE"))
        data[cam_id] = {
            "sri": sris,
            "top_segment": top[0],
            "top_sri": top[1],
            "top_label": top[2]
        }
    return jsonify(data)

@app.route("/api/alerts")
def api_alerts():
    rows = []
    if os.path.exists("alerts_log.csv"):
        with open("alerts_log.csv", "r") as f:
            reader = csv.DictReader(f)
            rows = list(reader)[-30:][::-1]
    return jsonify(rows)

@app.route("/api/logs")
def api_logs():
    # Placeholder
    return jsonify([{"Time": time.strftime("%Y-%m-%d %H:%M:%S"), "Message": "System running"}])

@app.route("/api/labels")
def api_labels():
    return jsonify(segment_labels)

@app.route("/save_label", methods=["POST"])
def save_label():
    if session.get("role") != "authority":
        return jsonify({"status": "unauthorized"}), 403
    data = request.json
    cam = data["cam"]
    seg = str(data["seg"])
    label = data["label"]
    if cam not in segment_labels:
        segment_labels[cam] = {}
    segment_labels[cam][seg] = label
    with open(segment_labels_path, "w") as f:
        json.dump(segment_labels, f)
    return jsonify({"status": "saved"})

@app.route("/capture_segments/<cam_id>", methods=["POST"])
def capture_segments(cam_id):
    if session.get("role") != "authority":
        return jsonify({"status": "unauthorized"}), 403
    if cam_id not in camera_frame:
        return jsonify({"status": "no_frame"}), 404
    frame_bytes = camera_frame[cam_id]
    frame = cv2.imdecode(np.frombuffer(frame_bytes, np.uint8), cv2.IMREAD_COLOR)
    h, w = frame.shape[:2]
    seg_h, seg_w = h // 3, w // 3
    os.makedirs("static/segments", exist_ok=True)
    for row in range(3):
        for col in range(3):
            seg = frame[row*seg_h:(row+1)*seg_h, col*seg_w:(col+1)*seg_w]
            cv2.imwrite(f"static/segments/{cam_id}_S{row*3 + col + 1}.jpg", seg)
    # Grid image
    grid_frame = frame.copy()
    for i in range(1, 3):
        cv2.line(grid_frame, (0, i*seg_h), (w, i*seg_h), (0, 255, 0), 2)
        cv2.line(grid_frame, (i*seg_w, 0), (i*seg_w, h), (0, 255, 0), 2)
    for row in range(3):
        for col in range(3):
            seg_id = row * 3 + col + 1
            text_pos = (col * seg_w + 10, row * seg_h + 30)
            cv2.putText(grid_frame, f"S{seg_id}", text_pos, cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 0, 0), 2)
    cv2.imwrite(f"static/segments/{cam_id}_grid.jpg", grid_frame)
    return jsonify({"status": "captured"})

@app.route("/manual_alert", methods=["POST"])
def manual_alert():
    if session.get("role") != "authority":
        return jsonify({"status": "unauthorized"}), 403
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
    msg = f"🚨 MANUAL ALERT - HIGH RISK\nTime: {timestamp}"
    send_telegram(msg)
    with open("alerts_log.csv", "a", newline="") as f:
        csv.writer(f).writerow([timestamp, "MANUAL", "HIGH RISK"])
    return jsonify({"status": "sent"})

if __name__ == "__main__":
    if not os.path.exists("alerts_log.csv"):
        with open("alerts_log.csv", "w", newline="") as f:
            csv.writer(f).writerow(["Time", "Type", "Message"])
    print("🚀 PRISM-SAFE 2.0 STARTED → http://127.0.0.1:5000")
    app.run(debug=False, host="0.0.0.0", port=5000)