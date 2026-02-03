import math
class BatteryManager:
    BATTERY_LOW_THRESHOLD = 20.0
    BATTERY_DRAIN_MOVE = 0.02
    BATTERY_DRAIN_IDLE = 0.0005
    BATTERY_CHARGE_RATE = 0.1
    
    def __init__(self, initial_level=100.0):
        self.battery_level = initial_level
        self.go_to_dock_requested = False

    def check_mission_viability(self, current_pose, target_room_name, delivery_points, cell_size):
        """
        Predicts if the robot can reach the room and return to a dock safely.
        """
        # 1. Get target coordinates from the dictionary
        target_rc = delivery_points[target_room_name]
        
        # 2. Estimate distance (using Euclidean distance as a proxy for path length)
        # We multiply by 1.2 to account for A* not being a perfectly straight line
        dist_to_room = math.sqrt((target_rc[1] - current_pose['x'])**2 + 
                                 (target_rc[0] - current_pose['y'])**2) * 1.2
        
        # 3. Calculate estimated drain 
        # (Dist / Cell_Size) gives approx. number of steps. 
        # We assume a round trip (dist * 2)
        total_estimated_steps = (dist_to_room * 2) / cell_size
        estimated_drain = total_estimated_steps * self.BATTERY_DRAIN_MOVE
        
        # 4. Decision: Can we do this and still have a 5% safety buffer above our 20% threshold?
        required_level = estimated_drain + self.BATTERY_LOW_THRESHOLD + 5.0
        
        return self.battery_level > required_level

    def update(self, mission_mode, robot_state, loop_count, time_now):
        # 1. Handle Charging (Logic: No drain while docked and finished)
        if mission_mode == "DOCKING" and robot_state == "FINISHED":
            if self.battery_level < 100.0:
                self.battery_level = min(100.0, self.battery_level + self.BATTERY_CHARGE_RATE)
            return

        # 2. Handle Drain
        if robot_state == "MOVING_TO_TARGET":
            self.battery_level = max(0.0, self.battery_level - self.BATTERY_DRAIN_MOVE)
        else:
            self.battery_level = max(0.0, self.battery_level - self.BATTERY_DRAIN_IDLE)

        # 3. Auto-Dock Trigger (If battery < 20% and not already docking)
        if self.battery_level <= self.BATTERY_LOW_THRESHOLD and mission_mode != "DOCKING":
            if not self.go_to_dock_requested:
                self.go_to_dock_requested = True

    def get_level(self):
        return self.battery_level

    def is_full(self):
        return self.battery_level >= 100.0

    def reset_dock_request(self):
        self.go_to_dock_requested = False