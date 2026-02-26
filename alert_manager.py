from datetime import datetime
import time

MAX_ALERTS = 50
ALERT_COOLDOWN = 20  # seconds between same camera alerts

alerts = []
last_sent_level = {}
last_sent_time = {}


# ===================== LEVEL CLASSIFICATION =====================
def classify_level(sri, predicted=0.0):
    sri = float(sri or 0.0)
    predicted = float(predicted or 0.0)

    # Prediction override
    if predicted > 0.75 and sri < 0.55:
        return "PREDICTED_HIGH"

    if sri < 0.30:
        return "SAFE"
    elif sri < 0.55:
        return "CAUTION"
    elif sri < 0.75:
        return "HIGH"
    else:
        return "CRITICAL"


# ===================== ACTION RECOMMENDATION =====================
def recommended_action(level):
    actions = {
        "SAFE": "No action required",
        "CAUTION": "Monitor situation",
        "HIGH": "Deploy staff to regulate crowd",
        "CRITICAL": "Initiate emergency crowd control protocol",
        "PREDICTED_HIGH": "Predicted high risk in 30-60 sec - Prepare intervention"
    }
    return actions.get(level, "Monitor")


# ===================== MAIN ALERT FUNCTION =====================
def add_alert(camera_id, sri_values, predicted_values=None):
    """
    Returns:
        should_send (bool)
        alert_info (dict)
    """

    # ---------- Safety checks ----------
    if not sri_values or len(sri_values) == 0:
        return False, {}

    if predicted_values is None:
        predicted_values = [0.0] * len(sri_values)

    try:
        max_sri = max(sri_values)
    except:
        max_sri = 0.0

    try:
        max_pred = max(predicted_values)
    except:
        max_pred = 0.0

    level = classify_level(max_sri, max_pred)

    alert = {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "camera": camera_id,
        "level": level,
        "sri_max": round(float(max_sri), 3),
        "action": recommended_action(level)
    }

    # ---------- Store recent alerts ----------
    alerts.append(alert)
    if len(alerts) > MAX_ALERTS:
        alerts.pop(0)

    # ---------- Telegram send logic ----------
    prev_level = last_sent_level.get(camera_id, "SAFE")
    now = time.time()
    last_time = last_sent_time.get(camera_id, 0)

    # Send only if:
    # 1) Level is HIGH / CRITICAL / PREDICTED_HIGH
    # 2) Level changed OR cooldown expired
    should_send = False

    if level in ["HIGH", "CRITICAL", "PREDICTED_HIGH"]:
        if level != prev_level:
            should_send = True
        elif (now - last_time) > ALERT_COOLDOWN:
            should_send = True

    if should_send:
        last_sent_level[camera_id] = level
        last_sent_time[camera_id] = now

    return should_send, alert