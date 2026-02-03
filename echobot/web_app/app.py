from flask import Flask, render_template, request, jsonify
import paho.mqtt.client as mqtt
from flask_cors import CORS
from threading import Lock
import json
import time
import threading


app = Flask(__name__)
CORS(app)

mqtt_client = None
latest_robot_message = None
broker = "localhost"
port = 1883
latest_battery = None

COMMAND_TOPIC = "robot/commands"
FALL_TOPIC = "robot/fall_alert"

latest_lock = Lock()
latest_fall_event = {
    "type": "FALL_ALERT",
    "room": None,
    "detected": False,
    "level": "CLEAR",
    "message": "",
    "received_at": None,
}

latest_status = None
status_lock = Lock()


def on_fall_connect(client, userdata, flags, rc):
    if rc == 0:
        print("Fall-listener connected to MQTT.")
        client.subscribe(FALL_TOPIC)
        print(f"Subscribed to {FALL_TOPIC}")
    else:
        print("Fall-listener failed connect, rc=", rc)

def on_fall_message(client, userdata, msg):
    global latest_fall_event
    try:
        payload = json.loads(msg.payload.decode("utf-8"))

        # normalize + add timestamp (helps dashboard dedupe)
        payload.setdefault("type", "FALL_ALERT")
        payload.setdefault("room", None)
        payload.setdefault("detected", False)
        payload.setdefault("level", "RED" if payload.get("detected") else "CLEAR")
        payload.setdefault("message", "")
        payload["received_at"] = time.time()

        with latest_lock:
            latest_fall_event = payload

        print("Received FALL event:", payload)
    except Exception as e:
        print("Error parsing FALL event:", e)

def start_fall_listener():
    client = mqtt.Client()
    client.on_connect = on_fall_connect
    client.on_message = on_fall_message
    client.connect(broker, port, 60)
    client.loop_forever()


def send_mqtt_command(topic, command):
    try:
        print(f"Publishing to MQTT: {topic} -> {command}")
        client = mqtt.Client()
        client.connect(broker, port, 60)
        client.loop_start()
        client.publish(topic, command)
        client.loop_stop()
        client.disconnect()
        print("Publish successful.")
    except Exception as e:
        print("MQTT Publish failed:", e)

def on_status_message(client, userdata, msg):
    global latest_status, latest_battery # Add latest_battery here
    try:
        data = json.loads(msg.payload.decode())
        with status_lock:
            latest_status = data
            # Sync the battery level so /get_battery works instantly
            latest_battery = data.get("battery") 
    except Exception as e:
        print("Bad status payload:", e)

# ONE-TIME MQTT SETUP AT MODULE LEVEL
mqtt_client = mqtt.Client()
mqtt_client.on_message = on_status_message
mqtt_client.connect(broker, port, 60)
mqtt_client.subscribe("robot/status")
mqtt_client.loop_start()

def on_telemetry_message(client, userdata, msg):
    global latest_robot_message, latest_battery
    latest_robot_message = msg.payload.decode()
    text = latest_robot_message.lower()
    if "battery" in text:
        import re
        m = re.search(r"(\d+(\.\d+)?)\s*%", text)
        if m:
            try:
                latest_battery = float(m.group(1))
            except:
                pass

# 3. Setup Telemetry Subscriber (add near your other MQTT setup)
telemetry_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
telemetry_client.on_message = on_telemetry_message
telemetry_client.connect("127.0.0.1", 1883, 60)
telemetry_client.subscribe("robot/telemetry")
telemetry_client.loop_start()

@app.route("/get_telemetry")
def get_telemetry():
    global latest_robot_message
    if latest_robot_message:
        # Debug print to terminal running Flask
        print(f"Dashboard Polling: Sending '{latest_robot_message}' to UI")
        
        msg = latest_robot_message
        latest_robot_message = None 
        return jsonify({"message": msg})
    return jsonify({"message": None})

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/send", methods=["POST"])
def send():
    data = request.json
    room_number = data.get("room")
    command = f"go_to_room_{room_number}"
    #send_mqtt_command(command)
    send_mqtt_command("robot/commands", command)
    return jsonify({"status": "Command sent", "command": command})

@app.route("/get_battery")
def get_battery():
    global latest_battery
    # Provide a default if the robot hasn't sent data yet
    val = latest_battery if latest_battery is not None else 0
    return jsonify({"battery": val})

@app.route("/dock", methods=["POST"])
def dock():
    send_mqtt_command("robot/cmd", "go_charge")
    return jsonify({"status": "Command sent", "command": "go_charge"})

@app.route("/fall_status", methods=["GET"])
def fall_status():
    with latest_lock:
        return jsonify(latest_fall_event)

@app.route("/status")
def status():
    with status_lock:
        if latest_status is None:
            return jsonify({"error": "no status yet"}), 503
        return jsonify(latest_status)

@app.route("/action", methods=["POST"])
def trigger_action():
    data = request.json
    action = data.get("action")
    room = data.get("room", "101")
    
    # Standardize room ID to match Supervisor (e.g., "room101")
    formatted_room = f"room{room}" if "room" not in str(room) else room

    if action == "talk_patient" or action == "talk":
        msg_text = data.get("message", "Hello") 
        command = f"talk:{msg_text}"
    else:
        # Standard commands like check_temp:room101
        command = f"{action}:{formatted_room}"
    
    print(f"Sending Command to Robot: {command}")
    
    # FIX: You must provide BOTH the topic and the command
    send_mqtt_command(COMMAND_TOPIC, command) 
    
    return jsonify({"status": "success", "sent_command": command})
    
    # Use your existing helper function to send the message
    # This avoids the 'mqtt_client is None' error
    

if __name__ == '__main__':
    t = threading.Thread(target=start_fall_listener, daemon=True)
    t.start()
    app.run(debug=True, port=5050)
    