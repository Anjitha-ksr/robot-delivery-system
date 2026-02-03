from controller import Robot
import paho.mqtt.client as mqtt

# Initialize Robot
robot = Robot()
timestep = int(robot.getBasicTimeStep())

# --- SMART ROOM DETECTION ---
# This automatically gets the name you set in Webots (e.g., "room101")
room_id = robot.getName().lower() 

# --- SMART INITIALIZATION (NEW) ---
# This reads the value you type into the 'customData' field in Webots
raw_data = robot.getCustomData()
try:
    current_temp = float(raw_data) if raw_data.strip() else 25.5
except ValueError:
    current_temp = 25.5 # Fallback if field is not a number

print(f"--- ECHO Sensor Starting: {room_id} (Initial Temp: {current_temp}°C) ---")

# Simulation variables
ac_on = False        
is_fire_active = False 

# MQTT Setup
def on_message(client, userdata, msg):
    global ac_on, is_fire_active
    command = msg.payload.decode()
    
    if command == "FIRE_START":
        is_fire_active = True
        ac_on = False 
    elif command == "ON":
        if not is_fire_active: # Fire overpowers AC safety
            ac_on = True
    elif command == "OFF":
        ac_on = False

# Unique Client ID prevents room conflicts on the broker
client = mqtt.Client(client_id=f"Sensor_{room_id}", callback_api_version=mqtt.CallbackAPIVersion.VERSION2)
client.on_message = on_message
client.connect("127.0.0.1", 1883, 60)

# Subscribe ONLY to this specific room's AC commands
client.subscribe(f"home/{room_id}/ac")
client.loop_start()

last_logic_time = 0

while robot.step(timestep) != -1:
    current_time = robot.getTime()
    
    # Run logic every 2 seconds of simulation time
    if current_time - last_logic_time >= 2.0:
        if is_fire_active:
            current_temp += 3.0  # Rapid fire spike
        elif ac_on:
            current_temp -= 0.05 # Cooling
        else:
            current_temp += 0.01 # Ambient warming
        
        current_temp = max(16.0, min(100.0, current_temp))
        
        # Publish to the specific room's topic
        client.publish(f"home/{room_id}/temp", f"{current_temp:.1f}")
        
        status = "🔥 FIRE" if is_fire_active else ("AC: ON" if ac_on else "AC: OFF")
        print(f"[{room_id.upper()}] Temp: {current_temp:.1f}°C | {status}")
        
        last_logic_time = current_time