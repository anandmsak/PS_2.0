from flask import Flask, render_template, Response, jsonify, request, session, redirect
from dotenv import load_dotenv
import os, time, requests, csv, threading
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
cameras = [{"id": "CAM1", "source": 0}]

workers = []
for cam in cameras:
    w = CameraWorker(cam["id"], cam["source"])
    w.start()
    workers.append(w)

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
                msg = f"""
🚨 AUTO ALERT — {alert_info['level']} CROWD DETECTED 🚨

📍 Camera: {cam_id}
🕒 Time: {alert_info['timestamp']}
🔢 Max SRI: {alert_info['sri_max']}
⚡ Action: {alert_info['action']}
                """.strip()
                send_telegram(msg)
                with open("alerts_log.csv", "a", newline="") as f:
                    csv.writer(f).writerow([alert_info['timestamp'], cam_id, f"AUTO {alert_info['level']}"])

threading.Thread(target=auto_alert_loop, daemon=True).start()

# ===================== ALL ROUTES (404 FIXED) =====================
@app.route("/", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username")
        password = request.form.get("password")
        if username in USERS and USERS[username]["password"] == password:
            session["role"] = USERS[username]["role"]
            return redirect("/authority")
    return render_template("login.html")

@app.route("/authority")
def authority():
    if session.get("role") != "authority":
        return redirect("/")
    return render_template("dashboard.html")

@app.route("/alerts")
def alerts_page():
    if session.get("role") != "authority":
        return redirect("/")
    return render_template("alerts.html")

@app.route("/logs")
def logs_page():
    if session.get("role") != "authority":
        return redirect("/")
    return render_template("logs.html")

@app.route("/settings")
def settings_page():
    if session.get("role") != "authority":
        return redirect("/")
    return render_template("settings.html")

@app.route("/video/<cam_id>")
def video(cam_id):
    def gen():
        while True:
            if cam_id in camera_frame:
                yield (b'--frame\r\nContent-Type: image/jpeg\r\n\r\n' + camera_frame[cam_id] + b'\r\n')
            time.sleep(0.08)
    return Response(gen(), mimetype='multipart/x-mixed-replace; boundary=frame')

@app.route("/api/status")
def api_status():
    data = {}
    for cam_id in camera_sri:
        sris = camera_sri[cam_id]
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
        with open("alerts_log.csv", "r", newline="") as f:
            reader = csv.DictReader(f)
            rows = list(reader)[-30:][::-1]
    return jsonify(rows)

@app.route("/api/logs")
def api_logs():
    return jsonify([{"Time": time.strftime("%Y-%m-%d %H:%M:%S"), "Message": "System running smoothly"}])

@app.route("/manual_alert", methods=["POST"])
def manual_alert():
    if session.get("role") != "authority":
        return jsonify({"status": "unauthorized"}), 403
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
    msg = f"🚨 MANUAL ALERT - HIGH RISK\nCamera: CAM1\nTime: {timestamp}"
    send_telegram(msg)
    with open("alerts_log.csv", "a", newline="") as f:
        csv.writer(f).writerow([timestamp, "CAM1", "MANUAL ALERT TRIGGERED"])
    return jsonify({"status": "sent"})

if __name__ == "__main__":
    if not os.path.exists("alerts_log.csv"):
        with open("alerts_log.csv", "w", newline="") as f:
            csv.writer(f).writerow(["Time", "Camera", "Message"])
    print("🚀 PRISM-SAFE 2.0 ELITE MODE STARTED → http://127.0.0.1:5000")
    app.run(debug=False, host="0.0.0.0", port=5000)