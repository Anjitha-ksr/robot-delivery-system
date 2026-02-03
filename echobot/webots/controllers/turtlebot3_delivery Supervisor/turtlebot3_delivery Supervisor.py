import paho.mqtt.client as mqtt
import threading
import json
from controller import Robot, Supervisor
import sys
import numpy as np
import math
import heapq # For A* priority queue
from battery_manager import BatteryManager
import pyttsx3
import threading

# --- INITIALIZE THE MANAGER (after robot = Supervisor()) ---
bat_mgr = BatteryManager(100.0)

# ===== MQTT CLIENT IMPLEMENTATION =====
# Global variables for MQTT communication
mqtt_client = None
new_command = None
command_lock = threading.Lock()
# --- MISSING GLOBAL VARIABLES (Add these near line 15-20) ---
temp_lock = threading.Lock()      # Prevents the NameError crash
latest_temps = {}                 # Stores data received from room sensors
FIRE_THRESHOLD = 50.0 

            # Required for the temperature logic

# MQTT Configuration
MQTT_BROKER = "localhost"
MQTT_PORT = 1883
MQTT_TOPIC = "robot/commands"

# --- Battery & Docking Configuration ---      
BATTERY_DRAIN_MOVE = 0.02      # per control step while moving
BATTERY_DRAIN_IDLE = 0.0005     # per control step while idle
BATTERY_LOW_THRESHOLD = 20.0   # trigger auto-docking below this

STATUS_TOPIC = "robot/status"
CMD_TOPIC = "robot/cmd"        # e.g. payload: "go_charge"

mission_mode = "IDLE"          # "IDLE", "DELIVERY", "DOCKING"
go_to_dock_requested = False   # set from MQTT command handler
current_room_name = None   # Last delivery target room, e.g. "Room102"


engine = pyttsx3.init()
engine.setProperty('rate', 150)
engine_lock = threading.Lock()

def speak_task(text):
    """Cleanly starts and stops the voice engine every time"""
    try:
        import pyttsx3
        # Initialize locally inside the thread to avoid 'loop already running' errors
        engine = pyttsx3.init()
        
        # Set a speed (optional)
        engine.setProperty('rate', 150)

        print(f"DEBUG: Speaking now: {text}")
        engine.say(text)
        
        # This starts the audio loop
        engine.runAndWait()
        
        # --- THE KEY FIX: Force the engine to stop and close the object ---
        engine.stop() 
        del engine # Completely remove the object from memory
        print("DEBUG: Speech task completed and engine cleared.")
        
    except Exception as e:
        print(f"Speech Error: {e}")
            
            
# ----Fall detection config---------
room_reached = False
current_target_room = None
fall_frames = 0
ALERT_TOPIC_FALL = "robot/alerts/fall"
ALERT_TOPIC_CLEAR = "robot/alerts/clear"  # optional
fall_checked_for_current_room = False


def speak_now(text):
    """Execution function for the background voice thread"""
    try:
        import pyttsx3
        # Local initialization inside the thread ensures safety and prevents the main loop from freezing
        engine = pyttsx3.init()
        engine.setProperty('rate', 150)
        
        engine.say(text)
        engine.runAndWait() # This blocking call stays inside this background thread
        
        # Cleanup ensures audio drivers are released
        engine.stop()
        del engine
    except Exception as e:
        print(f"Speech Thread Error: {e}")
        
# MQTT Callback Functions
def on_connect(client, userdata, flags, rc):
    if rc == 0:
        print("Connected to MQTT Broker!")
        client.subscribe(MQTT_TOPIC)
        client.subscribe(CMD_TOPIC)
        client.subscribe("home/+/temp")
        print(f"Subscribed to topics: {MQTT_TOPIC}, {CMD_TOPIC}")
    else:
        print(f"Failed to connect to MQTT Broker, return code {rc}")

def on_message(client, userdata, msg):
    # Ensure all global flags are accessible
    global new_command, go_to_dock_requested, latest_temps
    try:
        command = msg.payload.decode().strip()
        # print(f"Received MQTT message on {msg.topic}: {command}")
        
        # 1. Temperature Handling (Remains Unchanged)
        if "home/room" in msg.topic and "/temp" in msg.topic:
            room_id = msg.topic.split("/")[1]
            with temp_lock:
                latest_temps[room_id] = float(command)
            return

        # 2. Main Robot Commands (MQTT_TOPIC)
        if msg.topic == MQTT_TOPIC:
            if command.startswith("talk:"):
                msg_text = command.replace("talk:", "")
                
                # Visual Feedback: Update the 3D label immediately
                robot.setLabel(1, f"MESSAGE: {msg_text}", 0.2, 0.1, 0.1, 0x00FFFF, 0, "Arial")
                
                # Audio Feedback: Dispatch a fresh, independent thread
                t = threading.Thread(target=speak_task, args=(msg_text,))
                t.daemon = True # Closes if the main script stops
                t.start()
            else:
                # Navigation commands (e.g., go_to_room_101)
                with command_lock:
                    new_command = command

        # 3. High-level Commands (CMD_TOPIC)
        elif msg.topic == CMD_TOPIC:
            if command == "go_charge":
                with command_lock:
                    go_to_dock_requested = True # Triggers docking state machine

    except Exception as e:
        print(f"MQTT processing error: {e}")

def on_disconnect(client, userdata, rc):
    print("Disconnected from MQTT Broker")

def setup_mqtt():
    global mqtt_client
    try:
        mqtt_client = mqtt.Client()
        mqtt_client.on_connect = on_connect
        mqtt_client.on_message = on_message
        mqtt_client.on_disconnect = on_disconnect
        
        mqtt_client.connect(MQTT_BROKER, MQTT_PORT, 60)
        mqtt_client.loop_start()
        print("MQTT client setup completed")
        return True
    except Exception as e:
        print(f"Failed to setup MQTT client: {e}")
        return False

def cleanup_mqtt():
    global mqtt_client
    if mqtt_client:
        mqtt_client.loop_stop()
        mqtt_client.disconnect()


def publish_fall_alert(room):
    global mqtt_client
    if mqtt_client is None:
        print("[MQTT] No client, can't publish fall alert.")
        return

    alert = {
        "type": "FALL_ALERT",
        "room": room,
        "level": "RED",
        "message": f"Person fallen near {room} door",
        "time": robot.getTime()
    }
    mqtt_client.publish(ALERT_TOPIC_FALL, json.dumps(alert))
    print(f"[MQTT] FALL alert published for {room}")

def publish_clear(room):
    global mqtt_client
    if mqtt_client is None:
        return
    msg = {
        "type": "CLEAR",
        "room": room,
        "level": "GREEN",
        "message": f"No fall detected near {room}",
        "time": robot.getTime()
    }
    mqtt_client.publish(ALERT_TOPIC_CLEAR, json.dumps(msg))
    print(f"[MQTT] CLEAR published for {room}")

FALL_TOPIC = "robot/fall_alert"

def publish_fall_alert(room_name: str, detected: bool):
    """
    Publish fall status to MQTT so dashboard can display it.
    detected=True  -> RED alert
    detected=False -> CLEAR/OK
    """
    if mqtt_client is None:
        print("[MQTT] mqtt_client is None, cannot publish fall status")
        return

    payload = {
        "type": "FALL_ALERT",
        "room": room_name,
        "detected": bool(detected),
        "level": "RED" if detected else "CLEAR",
        "message": f"Person fallen near {room_name}" if detected else f"No fall near {room_name}",
    }

    try:
        mqtt_client.publish(FALL_TOPIC, json.dumps(payload))
        print(f"[MQTT] Published to {FALL_TOPIC}: {payload}")
    except Exception as e:
        print(f"[MQTT] Failed to publish fall alert: {e}")



def extract_room_from_command(command):
    """Extract room identifier from MQTT command"""
    if command.startswith("go_to_room_"):
        room_id = command.replace("go_to_room_", "")
        return f"Room{room_id.zfill(3)}"  # Convert "1" to "Room001", "101" to "Room101"
    return None

def plan_path_to_room(room_name, current_pose):
    """Plan a path to the specified room"""
    if room_name not in DELIVERY_POINTS:
        print(f"ERROR: Room '{room_name}' not found in delivery points")
        return None
    
    goal_cell_rc = DELIVERY_POINTS[room_name]
    current_cell_rc = world_to_cell_coords(current_pose["x"], current_pose["y"])
    
    print(f"Planning path from {current_cell_rc} to {room_name} at {goal_cell_rc}")
    
    # Validate cells
    if not (0 <= current_cell_rc[0] < MAP_ROWS and 0 <= current_cell_rc[1] < MAP_COLS):
        print(f"ERROR: Current position {current_cell_rc} is out of bounds")
        return None
    
    if not (0 <= goal_cell_rc[0] < MAP_ROWS and 0 <= goal_cell_rc[1] < MAP_COLS):
        print(f"ERROR: Goal position {goal_cell_rc} is out of bounds")
        return None
    
    # Find path
    cell_path = astar_search(abstract_hall_map, current_cell_rc, goal_cell_rc)
    if not cell_path:
        print(f"ERROR: No path found to {room_name}")
        return None
    
    # Convert to waypoints
    waypoints = []
    for r_cell, c_cell in cell_path:
        wp_x, wp_y_floor = cell_to_world_coords(r_cell, c_cell)
        waypoints.append((wp_x, wp_y_floor))
    
    print(f"Generated {len(waypoints)} waypoints to {room_name}")
    return waypoints

def plan_path_to_dock(current_pose):
    """Plan path from current pose to docking station Dock001."""
    return plan_path_to_room("Dock001", current_pose)
# ===== END MQTT CLIENT IMPLEMENTATION =====

# --- Setup ---
print("Python interpreter:", sys.executable)



robot = Supervisor()
timestep = int(robot.getBasicTimeStep())

# Initialize MQTT
mqtt_setup_success = setup_mqtt()
if not mqtt_setup_success:
    print("WARNING: MQTT setup failed, continuing without MQTT functionality")

# --- Devices ---
def initialize_device_simple(name, enable_func=True, ts=timestep):
    device = robot.getDevice(name)
    # Motors are typically not "enabled" with a timestep in the same way sensors are.
    if name not in ["left wheel motor", "right wheel motor"] and enable_func:
        device.enable(ts)
    print(f"{name} initialized")
    return device

left_motor = initialize_device_simple("left wheel motor", enable_func=False)
right_motor = initialize_device_simple("right wheel motor", enable_func=False)
lidar = robot.getDevice("LDS-01")
lidar.enable(timestep)
lidar.enablePointCloud()
print("LiDAR initialized")
# Initialize the Speaker
speaker = robot.getDevice("speaker")
# We don't need to 'enable' speakers with a timestep like sensors
print("Speaker initialized")

left_motor.setPosition(float('inf'))
right_motor.setPosition(float('inf'))
left_motor.setVelocity(0.0)
right_motor.setVelocity(0.0)

# --- Robot Parameters ---
MOVE_SPEED = 6 # Adjusted to your working value
TURN_SPEED = 2.4 # Adjusted to your working value
CELL_SIZE = 0.25 # Your cell size
DISTANCE_THRESHOLD = 0.05
ANGLE_THRESHOLD = math.radians(2.0)
print("ANGLE_THRESHOLD (radians):", ANGLE_THRESHOLD)

# --- Supervisor Node Access ---
ROBOT_DEF_NAME = "TURTLEBOT3_BURGER"
robot_node = robot.getFromDef(ROBOT_DEF_NAME)
if not robot_node:
    print(f"CRITICAL: Robot node '{ROBOT_DEF_NAME}' not found.")
    sys.exit()

trans_field = robot_node.getField("translation")
rot_field = robot_node.getField("rotation") # You are using this for theta
if not trans_field or not rot_field:
    print("CRITICAL: Cannot access translation/rotation fields.")
    sys.exit()
print("Supervisor fields for robot pose acquired.")

# --- Pose Getter (from your working code) ---
# This function assumes your robot navigates on the Webots Global X-Y plane,
# and Webots Global Z is its "up" direction (theta is rotation around this Z).
def get_supervisor_pose():
    current_p = {} # Local dict for current iteration's pose
    pos_vec = trans_field.getSFVec3f() # Webots [Global_X, Global_Y, Global_Z_Up]
    current_p["x"] = pos_vec[0] # Your floor X is Webots Global X
    current_p["y"] = pos_vec[1] # Your floor Y is Webots Global Y

    rot_value = rot_field.getSFRotation() # [axis_x, axis_y, axis_z_up, angle_rad]
    axis_x, axis_y, axis_z_up, angle_rad = rot_value[0], rot_value[1], rot_value[2], rot_value[3]

    theta = 0.0
    # If robot is Z-up, yaw is rotation around its local Z (which is Webots global Z)
    if abs(axis_z_up) > 0.95: # Check if Z_up is the dominant rotation axis
        theta = angle_rad * math.copysign(1.0, axis_z_up)
    else:
        orientation_quaternion = robot_node.getOrientation() # [qx, qy, qz, qw]
        qx, qy, qz, qw = orientation_quaternion[0], orientation_quaternion[1], orientation_quaternion[2], orientation_quaternion[3]
        # Yaw around Z-axis for a Z-up system (standard Euler ZYX or similar)
        siny_cosp = 2 * (qw * qz + qx * qy)
        cosy_cosp = 1 - 2 * (qy * qy + qz * qz) # This uses qy, qz, implying yaw is rotation for Z axis (roll,pitch,yaw)
        theta = math.atan2(siny_cosp, cosy_cosp)

    current_p["theta"] = math.atan2(math.sin(theta), math.cos(theta)) # Normalize
    return current_p


# --- Grid Map & Pathfinding Configuration ---
# These X_ORIGIN and Y_ORIGIN are for YOUR X-Y floor plane.
# They map to Webots Global X and Webots Global Y respectively.
# You need to set these based on where you want cell (0,0) of your abstract_hall_map
# to be located in the Webots Global X-Y plane.
# EXAMPLE: If robot starts at (Webots_X=-1.85, Webots_Y=1.63) and this is center of cell (map_row=1, map_col=1)
# X_ORIGIN_FLOOR = -1.85 - (1 + 0.5) * CELL_SIZE => -1.85 - 0.75 = -2.60
# Y_ORIGIN_FLOOR =  1.63 - (1 + 0.5) * CELL_SIZE =>  1.63 - 0.75 =  0.88
X_ORIGIN_FLOOR = -14.225 # MUST BE ADJUSTED FOR YOUR WORLD AND abstract_hall_map ALIGNMENT
Y_ORIGIN_FLOOR =  -5.225 # MUST BE ADJUSTED

# This calculation should be done AFTER initial_supervisor_x, _y_floor are read
# and INTENDED_START_MAP_ROW/COL are defined.
# INTENDED_START_MAP_ROW = 38
# INTENDED_START_MAP_COL = 37
# X_ORIGIN_FLOOR = initial_supervisor_x - (INTENDED_START_MAP_COL + 0.5) * CELL_SIZE
# Y_ORIGIN_FLOOR = initial_supervisor_y_floor - (INTENDED_START_MAP_ROW + 0.5) * CELL_SIZE
# print(f"Calculated Origins: X_ORIGIN_FLOOR={X_ORIGIN_FLOOR:.3f}, Y_ORIGIN_FLOOR={Y_ORIGIN_FLOOR:.3f}")


# abstract_hall_map = [
    # [1, 1, 1, 1, 1, 1, 1],
    # [1, 0, 0, 0, 1, 0, 1], # Example: Robot starts at (1,1) -> (X=-1.85, Y=1.63) if origins above are used
    # [1, 0, 1, 0, 1, 0, 1], # Goal could be (1,5) -> cell content map[1][5] should be 0
    # [1, 0, 0, 0, 0, 0, 1],
    # [1, 1, 1, 1, 1, 1, 1]
# ]
MAP_ROWS = 61
MAP_COLS = 76 
abstract_hall_map = [
    [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1], # Row 58
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 57
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 56
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 55
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 54
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 53
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 52
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 51
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 50
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 49
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 48
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 47
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 46
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 45
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 44
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 43
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 42
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 41
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 40
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 39
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 38
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 37
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 36
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 35
    [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 34
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 33
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 32
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1], # Row 31
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1], # Row 30
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 29
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1], # Row 28
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 27
    [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 26
    [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 25
    [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 24
    [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 23
    [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 22
    [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 21
    [1, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 20
    [1, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 19
    [1, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 18
    [0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 17
    [0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 16
    [0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 15
    [1, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 14
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 13
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 12
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 11
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 10
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 9
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 8
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 7
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 6
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 5
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 4
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 3
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 2
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1],
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1],
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1], # Row 1
    [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1]  # Row 0 (This is the last row for MAP_COLS = 59)
    # ... Rows 59 to 75 would also be all 1s if they are part of the bottom border
]


def cell_to_world_coords(row, col):
    # Converts abstract_hall_map (row, col) to Webots (Global X, Global Y) of cell center
    world_x = X_ORIGIN_FLOOR + (col + 0.5) * CELL_SIZE
    world_y_floor = Y_ORIGIN_FLOOR + (row + 0.5) * CELL_SIZE # This is Webots Global Y
    return world_x, world_y_floor

def world_to_cell_coords(world_x, world_y_floor):
    # Converts Webots (Global X, Global Y) to abstract_hall_map (row, col)
    col = math.floor((world_x - X_ORIGIN_FLOOR) / CELL_SIZE)
    row = math.floor((world_y_floor - Y_ORIGIN_FLOOR) / CELL_SIZE)
    col = max(0, min(col, MAP_COLS - 1))
    row = max(0, min(row, MAP_ROWS - 1))
    return int(row), int(col)

# --- A* Pathfinding Algorithm ---
class AStarNode:
    def __init__(self, parent=None, position=None):
        self.parent = parent; self.position = position
        self.g = 0; self.h = 0; self.f = 0
    def __eq__(self, other): return self.position == other.position
    def __lt__(self, other): return self.f < other.f
    def __hash__(self): return hash(self.position)

def heuristic(node_pos, goal_pos): # Manhattan distance
    return abs(node_pos[0] - goal_pos[0]) + abs(node_pos[1] - goal_pos[1])

def astar_search(grid_map_data, start_rc, goal_rc):
    rows, cols = len(grid_map_data), len(grid_map_data[0])
    start_node, goal_node = AStarNode(None, start_rc), AStarNode(None, goal_rc)
    open_list, closed_set = [], set()
    heapq.heappush(open_list, start_node)
    movements = [(0, -1), (0, 1), (-1, 0), (1, 0)] # N, E, S, W

    while open_list:
        current_node = heapq.heappop(open_list)
        closed_set.add(current_node.position)
        if current_node.position == goal_node.position:
            path = []; temp = current_node
            while temp: path.append(temp.position); temp = temp.parent
            return path[::-1]
        children = []
        for move in movements:
            node_pos = (current_node.position[0] + move[0], current_node.position[1] + move[1])
            if not (0 <= node_pos[0] < rows and 0 <= node_pos[1] < cols and grid_map_data[node_pos[0]][node_pos[1]] == 0):
                continue
            children.append(AStarNode(current_node, node_pos))
        for child in children:
            if child.position in closed_set: continue
            child.g = current_node.g + 1
            child.h = heuristic(child.position, goal_node.position)
            child.f = child.g + child.h
            if not any(open_node for open_node in open_list if child == open_node and child.g >= open_node.g):
                heapq.heappush(open_list, child)
    return None

# --- Initialization with Pathfinding ---
for _ in range(5): robot.step(timestep) # Settle
current_pose = get_supervisor_pose() # Use your definition of x,y,theta for current_pose dict
initial_supervisor_x = current_pose["x"]
initial_supervisor_y_floor = current_pose["y"] # This is Webots Global Y
print(f"Initial Supervisor Pose: x={initial_supervisor_x:.2f}, y_floor={initial_supervisor_y_floor:.2f}, theta={math.degrees(current_pose['theta']):.1f}°")

start_cell_rc = world_to_cell_coords(initial_supervisor_x, initial_supervisor_y_floor)
print(f"Robot starting in abstract cell: {start_cell_rc}")

# --- Named Delivery Points and Goal Setting ---
DELIVERY_POINTS = {
    "Room001": (26,46),   # Support room commands like go_to_room_1
    "Room002": (43, 48),
    "Room003": (30, 22),
    "Room101": (26,46),   # Support room commands like go_to_room_101
    "Room102": (43, 48),
    "Room103": (34, 23),
    # Add more rooms as needed
    # Docking station: choose a free cell close to your charger in the map
    "Dock001": (36, 27),
}

#Debug PoINTs 
print("ROOM 3 world cells")
dock_row, dock_col = world_to_cell_coords(-8.1883,3.72069)
print(dock_row, dock_col)

# # --- Debug: world pose of Dock001 for aligning dock pad ---
# dock_row, dock_col = DELIVERY_POINTS["Dock001"]
# dock_x, dock_y = cell_to_world_coords(dock_row, dock_col)
# print(f"Dock001 world pose (for pad): x={dock_x:.2f}, y={dock_y:.2f}")


# #_CHOOSE_YOUR_GOAL_HERE_
# chosen_goal_name = "Room103" # Change this to test different destinations

WAYPOINTS = []
current_waypoint_index = 0
robot_state = "IDLE"
target_pose = {"x": 0.0, "y": 0.0}
print("\n--- ALIA-DELIVERY Robot Controller (Pathfinding on X-Y Floor) ---")
print("Waiting for MQTT commands...")


def expected_range_from_map(pose, ray_angle, step=0.05, max_check=3.0):
    """
    Raycast in the grid map to estimate expected distance to nearest STATIC obstacle.
    Returns expected distance (meters) until a map obstacle (1) is hit.
    """
    x0, y0 = pose["x"], pose["y"]
    th = pose["theta"] + ray_angle

    dist = 0.0
    while dist < max_check:
        x = x0 + dist * math.cos(th)
        y = y0 + dist * math.sin(th)

        r, c = world_to_cell_coords(x, y)
        if abstract_hall_map[r][c] == 1:
            return dist

        dist += step

    return max_check


def detect_fall_with_lidar():
    ranges = lidar.getRangeImage()
    if not ranges:
        return False

    fov = lidar.getFov()
    res = lidar.getHorizontalResolution()
    max_range = lidar.getMaxRange()

    # widen front cone to reduce misses
    front_deg = 80
    front_rad = math.radians(front_deg)

    dynamic_hits = 0

    for i, r in enumerate(ranges):
        # invalid
        if r <= 0.05 or r >= max_range or math.isinf(r) or math.isnan(r):
            continue

        # front angle
        angle = -fov / 2.0 + (i / (res - 1)) * fov
        if abs(angle) > front_rad:
            continue

        # limit detection distance (increase a bit to reduce misses)
        if r > 2.0:
            continue

        # expected static distance from map
        expected = expected_range_from_map(current_pose, angle, step=0.05, max_check=2.5)

        # dynamic object if LiDAR sees something MUCH closer than map expects
        # margin is important to avoid noise near walls
        if r < (expected - 0.25):
            dynamic_hits += 1

    # threshold: tune this (start low to avoid false negatives)
    if dynamic_hits >= 30:
        print(f"[FALL] Dynamic obstacle detected. hits={dynamic_hits}")
        return True

    return False


# --- Main Control Loop ---
loop_count = 0
while robot.step(timestep) != -1:
    loop_count += 1
    current_pose = get_supervisor_pose()  # Updates current_pose with "x", "y", "theta"


    # --- Battery update via Helper Module ---
    # This handles drain, charging, and the 20% threshold check
    bat_mgr.update(mission_mode, robot_state, loop_count, robot.getTime())
    battery_level = bat_mgr.get_level()  # Sync local variable for MQTT status

    # Check if the manager triggered an auto-dock request
    if bat_mgr.go_to_dock_requested:
        with command_lock:
            go_to_dock_requested = True
        bat_mgr.reset_dock_request() # Clear flag so it only triggers once

# ===== MQTT COMMAND PROCESSING =====
    # 1. Update battery status from helper module
    bat_mgr.update(mission_mode, robot_state, loop_count, robot.getTime())
    battery_level = bat_mgr.get_level()  # Ensure local variable is updated for dashboard

    # 2. Check if Battery Manager triggered an auto-dock request
    if bat_mgr.go_to_dock_requested:
        with command_lock:
            go_to_dock_requested = True
        bat_mgr.reset_dock_request() # Reset flag once captured

    # 3. Process MQTT Message Queue
    with command_lock:
        if new_command:
            print(f"\n=== Processing MQTT Command: {new_command} ===")

            # 0. Block deliveries while charging at dock
            if (mission_mode == "DOCKING"
                    and robot_state == "FINISHED"
                    and battery_level < 100.0):
                print(f"Ignoring command {new_command} while charging (battery={battery_level:.1f}%).")
                new_command = None

            else:
                # 1. NAVIGATION COMMANDS: go_to_room_XXX
                room_name = extract_room_from_command(new_command)
                if room_name:
                    print(f"DEBUG: Analyzing energy requirements for {room_name}...")
                    
                    # --- INTELLIGENT GATEKEEPER ---
                    # Logic: Predictive check before path planning
                    if bat_mgr.check_mission_viability(current_pose, room_name, DELIVERY_POINTS, CELL_SIZE):
                        new_waypoints = plan_path_to_room(room_name, current_pose)
                        if new_waypoints:
                            left_motor.setVelocity(0.0); right_motor.setVelocity(0.0)
                            WAYPOINTS = new_waypoints
                            current_waypoint_index = 0
                            robot_state = "IDLE"
                            mission_mode = "DELIVERY"
                            current_room_name = room_name
                            print(f"Mission Accepted: Path found to {room_name}")
                        else:
                            print(f"Failed to plan path to {room_name}")
                    else:
                        # MISSION REJECTED due to predictive energy modeling
                        print(f"COGNITIVE ALERT: Insufficient battery ({battery_level:.1f}%) for round-trip to {room_name}!")
                        print("Rejecting mission to prioritize charging.")
                        
                        # Trigger docking immediately
                        go_to_dock_requested = True 
                
                # 2. ACTION COMMANDS: talk, check_temp, fire_mishap
                elif ":" in new_command:
                    action, target_data = new_command.split(":", 1)
                    if action == "talk":
                        pending_speech_msg = target_data
                        if speaker: speaker.speak(target_data, 1.0)
                        print(f"Speech queued: {pending_speech_msg}")

                    elif action == "check_temp":
                        search_key = target_data if target_data.startswith("room") else f"room{target_data}"
                        search_key = search_key.lower()
                        with temp_lock:
                            temp = latest_temps.get(search_key, None)
                        if temp is not None:
                            if temp >= FIRE_THRESHOLD:
                                status = "🚨 CRITICAL"; mqtt_client.publish(f"home/{search_key}/ac", "OFF")
                                control_note = "FIRE MISHAP! Emergency Services Contacted."
                            elif temp > 26.0:
                                status = "HOT"; mqtt_client.publish(f"home/{search_key}/ac", "ON")
                                control_note = "AC Activated"
                            else:
                                status = "✅Optimal"; mqtt_client.publish(f"home/{search_key}/ac", "OFF")
                                control_note = "Climate Stable"
                            mqtt_client.publish("robot/telemetry", f"{search_key.upper()}: {temp:.1f}C ({status}). {control_note}")
                        else:
                            mqtt_client.publish("robot/telemetry", f"{search_key.upper()}: No data available.")

                    elif action == "fire_mishap":
                        search_key = target_data if target_data.startswith("room") else f"room{target_data}"
                        mqtt_client.publish(f"home/{search_key}/ac", "FIRE_START")
                        mqtt_client.publish("robot/telemetry", f"CRITICAL: Fire started in {search_key.upper()}...")

                new_command = None # Clear once processed

    # 4. SPEECH EXECUTION (Keeps colleague's visual and audio updates)
    try:
        if 'pending_speech_msg' in globals() and pending_speech_msg:
            robot.setLabel(1, f"MESSAGE: {pending_speech_msg}", 0.2, 0.1, 0.1, 0x00FFFF, 0, "Arial")
            print(f"🎙️ Robot Engine speaking: {pending_speech_msg}")
            engine.say(pending_speech_msg) 
            engine.runAndWait() 
            pending_speech_msg = None 
    except Exception as e:
        print(f"Voice Output Error: {e}")

    # 5. PRIORITY: Execute Docking if requested (Captures auto-docking)
    if go_to_dock_requested:
        print(f"Docking Triggered. Battery: {battery_level:.1f}%")
        new_waypoints = plan_path_to_dock(current_pose)
        if new_waypoints:
            left_motor.setVelocity(0.0); right_motor.setVelocity(0.0)
            WAYPOINTS = new_waypoints
            current_waypoint_index = 0
            robot_state = "IDLE"
            mission_mode = "DOCKING"
            print("Auto-docking mission activated.")
            go_to_dock_requested = False
        else:
            print("Failed to plan path to Dock001.")
            go_to_dock_requested = False


    
    # --- Publish robot status over MQTT ---
    if mqtt_client:
        status_msg = {
            "x": current_pose["x"],
            "y": current_pose["y"],
            "theta_deg": math.degrees(current_pose["theta"]),
            "battery": battery_level,
            "state": robot_state,
            "mission_mode": mission_mode,
        }
        try:
            mqtt_client.publish(STATUS_TOPIC, json.dumps(status_msg))
        except Exception as e:
            print(f"Failed to publish status: {e}")

    # Periodic debug print
    if loop_count % 50 == 0:  # Print less frequently
        if robot_state != "FINISHED" and current_waypoint_index < len(WAYPOINTS):
            current_target_for_print = WAYPOINTS[current_waypoint_index]
            print(f"[{robot.getTime():.2f}] State:{robot_state} | Cur:(x={current_pose['x']:.2f},"
                  f"y={current_pose['y']:.2f},θ={math.degrees(current_pose['theta']):.1f}°) "
                  f"| TargWP_idx:{current_waypoint_index} "
                  f"(x={current_target_for_print[0]:.2f},y={current_target_for_print[1]:.2f})")
        elif robot_state == "FINISHED":
            print(f"[{robot.getTime():.2f}] State: FINISHED. Robot idle at "
                  f"(x={current_pose['x']:.2f},y={current_pose['y']:.2f})")

# ===== STATE MACHINE =====
    if robot_state == "IDLE":
        left_motor.setVelocity(0.0)
        right_motor.setVelocity(0.0)
        
        # Check if there are more waypoints to visit
        if current_waypoint_index < len(WAYPOINTS):
            target_pose["x"] = WAYPOINTS[current_waypoint_index][0]
            target_pose["y"] = WAYPOINTS[current_waypoint_index][1]
            print(f"[{robot.getTime():.2f}] IDLE: New Target WP {current_waypoint_index} -> x={target_pose['x']:.2f}, y={target_pose['y']:.2f}")
            robot_state = "TURNING_TO_TARGET"
        else:
            # NO MORE WAYPOINTS: We have arrived at the final destination
            if WAYPOINTS:
                print(f"[{robot.getTime():.2f}] All waypoints reached. Arrived at {current_room_name if current_room_name else 'Dock'}.")

            # 1. Perform Care Actions / Fall Detection upon arrival
            room_reached = True
            detected = False
            try:
                detected = detect_fall_with_lidar()
                if detected:
                    print(f"[FALL] ALERT: Potential fall detected near {current_room_name}")
                else:
                    print("[FALL] Area clear. No person detected.")
            except Exception as e:
                print(f"[FALL] Sensor check failed: {e}")

            # 2. Alert the Dashboard
            publish_fall_alert(current_room_name if current_room_name else "Dock", detected)

            # 3. Handle Mission Cleanup
            if mission_mode == "DELIVERY":
                # Delivery complete: reset room name and return to general idle
                if bat_mgr.get_level() > bat_mgr.BATTERY_LOW_THRESHOLD:
                    current_room_name = None 
                mission_mode = "IDLE"
            elif mission_mode == "DOCKING":
                # Stay in DOCKING mode so the FINISHED state triggers charging
                print(f"[{robot.getTime():.2f}] Successfully docked. Commencing charge.")
            
            # 4. Final State Transition
            robot_state = "FINISHED"

    elif robot_state == "TURNING_TO_TARGET":
        dx = target_pose["x"] - current_pose["x"]
        dy = target_pose["y"] - current_pose["y"]
        desired_theta = math.atan2(dy, dx)

        angle_error = math.atan2(math.sin(desired_theta - current_pose["theta"]), 
                                 math.cos(desired_theta - current_pose["theta"]))

        if abs(angle_error) > ANGLE_THRESHOLD:
            # Sharp turn in place
            v = TURN_SPEED if angle_error < 0 else -TURN_SPEED
            left_motor.setVelocity(v)
            right_motor.setVelocity(-v)
        else:
            # Alignment complete
            left_motor.setVelocity(0.0)
            right_motor.setVelocity(0.0)
            print(f"[{robot.getTime():.2f}] Aligned. Moving to target...")
            robot_state = "MOVING_TO_TARGET"

    elif robot_state == "MOVING_TO_TARGET":
        dx = target_pose["x"] - current_pose["x"]
        dy = target_pose["y"] - current_pose["y"]
        distance = math.sqrt(dx**2 + dy**2)

        desired_theta_while_moving = math.atan2(dy, dx)
        angle_error_while_moving = math.atan2(math.sin(desired_theta_while_moving - current_pose["theta"]), 
                                             math.cos(desired_theta_while_moving - current_pose["theta"]))

        # --- LOGICAL FIX: ROBUST ARRIVAL ---
        # If we are within threshold OR very close with high angular error, accept it.
        if distance <= DISTANCE_THRESHOLD or (distance < 0.08 and abs(angle_error_while_moving) > ANGLE_THRESHOLD):
            left_motor.setVelocity(0.0)
            right_motor.setVelocity(0.0)
            print(f"[{robot.getTime():.2f}] Arrived at WP {current_waypoint_index}. Dist: {distance:.3f}m")
            current_waypoint_index += 1
            robot_state = "IDLE"

        # --- LOGICAL FIX: ANGULAR HYSTERESIS ---
        # Don't oscillate; only stop to re-align if error becomes significantly large (2.5x threshold)
        elif abs(angle_error_while_moving) > (ANGLE_THRESHOLD * 2.5):
            print(f"[{robot.getTime():.2f}] Drift detected. Correcting heading...")
            robot_state = "TURNING_TO_TARGET"
            left_motor.setVelocity(0.0)
            right_motor.setVelocity(0.0)

        else:
            # Proceed forward
            left_motor.setVelocity(MOVE_SPEED)
            right_motor.setVelocity(MOVE_SPEED)

    elif robot_state == "FINISHED":
        # Ensure robot is stationary
        left_motor.setVelocity(0.0)
        right_motor.setVelocity(0.0)

        if mission_mode == "DOCKING":
            # battery_level is updated by bat_mgr.update() at the top of the main loop
            if bat_mgr.is_full():
                if current_room_name is not None:
                    print(f"[{robot.getTime():.2f}] 100% Charge. Resuming mission to {current_room_name}.")
                    new_waypoints = plan_path_to_room(current_room_name, current_pose)
                    if new_waypoints:
                        WAYPOINTS = new_waypoints
                        current_waypoint_index = 0
                        mission_mode = "DELIVERY"
                        robot_state = "IDLE"
                    else:
                        print(f"[{robot.getTime():.2f}] Error: Path replan failed. Staying at dock.")
                else:
                    if loop_count % 200 == 0:
                        print(f"[{robot.getTime():.2f}] Fully charged. Standing by at dock.")
        else:
            # Normal Idle after Delivery
            if loop_count % 200 == 0:
                print(f"[{robot.getTime():.2f}] Task complete. Standing by.")


# Cleanup MQTT on exit
cleanup_mqtt()
print(f"[{robot.getTime():.2f}] Controller exiting.")
