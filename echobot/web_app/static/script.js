function createParticles() {
    const particlesContainer = document.querySelector(".particles");
    const particleCount = 25;

    for (let i = 0; i < particleCount; i++) {
        const particle = document.createElement("div");
        particle.className = "particle";
        particle.style.left = Math.random() * 100 + "%";
        particle.style.top = Math.random() * 100 + "%";
        particle.style.animationDelay = Math.random() * 5 + "s";
        particle.style.animationDuration = 3 + Math.random() * 4 + "s";
        particlesContainer.appendChild(particle);
    }
}

// Initialize particles
createParticles();

let selectedRoom = "101"; // Default selected room

// send button click listener
document.addEventListener("click", function (e) {
    if (e.target.closest(".room-card")) {
        const card = e.target.closest(".room-card");
        const room = card.dataset.room;

        // Remove previous selection
        document
            .querySelectorAll(".room-card")
            .forEach((c) => c.classList.remove("selected"));

        // Add selection to clicked room card
        card.classList.add("selected");
        selectedRoom = room;
    }
});

function pollStatus() {
  fetch("/status")
    .then(res => res.json())
    .then(data => {
      const el = document.getElementById("battery-display");
      if (!el || data.error || data.battery === undefined) return;
      el.textContent = `Battery: ${data.battery.toFixed(1)}%`;
      if (data.battery <= 20) {
        el.classList.add("battery-low");
      } else {
        el.classList.remove("battery-low");
      }
    })
    .catch(() => {});
}

setInterval(pollStatus, 1000);


function sendRoomCommand() {
    const room = selectedRoom;
    const statusEl = document.getElementById("status");
    const button = document.querySelector(".send-button");

    // 1. Pre-check: Is the robot busy charging?
    // We fetch /status to enforce the 'Charging Priority' rule in the UI
    fetch("/status")
        .then(res => res.json())
        .then(data => {
            const isDocked = (data.mission_mode === "DOCKING" && data.state === "FINISHED");
            const isBatteryFull = (data.battery >= 100);

            if (isDocked && !isBatteryFull) {
                // BLOCK THE COMMAND: Robot must finish charging first
                statusEl.innerHTML = `⚠️ Charging Priority: Robot is at ${data.battery.toFixed(0)}%. Please wait for 100% or use manual override.`;
                statusEl.className = "status-failure";
                return;
            }

            // 2. If not blocked, proceed with the navigation command
            executeRoomNavigation(room, button, statusEl);
        })
        .catch(() => {
            // If status check fails (e.g., server down), try to send anyway as a fallback
            executeRoomNavigation(room, button, statusEl);
        });
}

/**
 * Helper function to handle the actual API call to /send
 */
function executeRoomNavigation(room, button, statusEl) {
    // UI Feedback: Loading state
    button.style.opacity = "0.7";
    button.style.pointerEvents = "none";
    statusEl.innerHTML = `<div class="loading-spinner"></div> Dispatching robot to Room ${room}...`;
    statusEl.className = "status-loading";

    fetch("/send", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ room: room }),
    })
    .then((res) => res.json())
    .then((data) => {
        // Success state
        statusEl.innerHTML = `🚀 Mission Accepted: heading to Room ${room}`;
        statusEl.className = "status-success";
    })
    .catch((error) => {
        // Error state
        statusEl.innerHTML = "❌ Connection Error: Could not reach the robot.";
        statusEl.className = "status-failure";
    })
    .finally(() => {
        // Reset button state after a short delay
        setTimeout(() => {
            button.style.opacity = "1";
            button.style.pointerEvents = "auto";
        }, 1200);
    });
}

function updateFallBox(data) {
  const box = document.getElementById("fallBox");
  if (!box) return;

  // Hide at startup (no room / no data)
  if (!data || !data.room) {
    box.className = "fall-box hidden";
    box.innerHTML = "";
    return;
  }

  if (data.detected) {
    box.className = "fall-box red";
    box.innerHTML = "🚨 " + (data.message || "Fall detected") ;
  } else {
    box.className = "fall-box hidden";
    box.innerHTML = "";
  }
}

function pollFallStatus() {
  fetch("/fall_status")
    .then((r) => r.json())
    .then((data) => updateFallBox(data))
    .catch(() => {});
}

// ONLY ONE interval
setInterval(pollFallStatus, 1000); // (you can keep 500, but 1000 is cleaner)
pollFallStatus();

// Function to handle Care Action buttons
// function triggerAction(actionType) {
//     const consoleEl = document.getElementById("robot-console");
//     const msgInput = document.getElementById("patient-msg"); // The text box
//     const messageValue = msgInput ? msgInput.value : "";

//     const payload = { 
//         action: actionType, 
//         room: selectedRoom,
//         message: messageValue // <--- SEND THE DYNAMIC TEXT HERE
//     };
//     // Add a local timestamp for the log
//     const timestamp = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
//     consoleEl.innerHTML += `<br>[${timestamp}] > Sending: ${actionType}...`;

//     fetch("/action", {
//         method: "POST",
//         headers: { "Content-Type": "application/json" },
//         body: JSON.stringify({ action: actionType }),
//     })
//     .then(res => res.json())
//     .then(data => {
//         consoleEl.innerHTML += `<br>[${timestamp}] > ✅ ${data.status}`;
//         // Auto-scroll the console to the bottom
//         consoleEl.scrollTop = consoleEl.scrollHeight;
//     })
//     .catch(error => {
//         consoleEl.innerHTML += `<br>[${timestamp}] > ❌ Error sending action.`;
//     });
// }
// Function to fetch robot responses and display them in the console

function triggerAction(actionType) {
    const consoleEl = document.getElementById("robot-console");
    const msgInput = document.getElementById("patient-msg");
    const messageValue = msgInput ? msgInput.value : "";

    const payload = { 
        action: actionType, 
        room: selectedRoom, // This is your "101", "102", etc.
        message: messageValue 
    };

    const timestamp = new Date().toLocaleTimeString();
    consoleEl.innerHTML += `<br>[${timestamp}] > Sending: ${actionType} for Room ${selectedRoom}...`;

    fetch("/action", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload), // FIX: Send the whole payload object
    })
    .then(res => {
        if (!res.ok) throw new Error('Server error');
        return res.json();
    })
    .then(data => {
        consoleEl.innerHTML += `<br>[${timestamp}] > ✅ success`;
        consoleEl.scrollTop = consoleEl.scrollHeight;
    })
    .catch(error => {
        consoleEl.innerHTML += `<br>[${timestamp}] > ❌ Error sending action: ${error.message}`;
    });
}
function updateRobotResponses() {
    const consoleEl = document.getElementById("robot-console");

    fetch('/get_telemetry')
        .then(response => response.json())
        .then(data => {
            if (data.message) {
                // 1. Realistic Timestamp: 24-hour format (e.g., [01:52:36])
                const timestamp = new Date().toLocaleTimeString([], { 
                    hour12: false, 
                    hour: '2-digit', 
                    minute: '2-digit', 
                    second: '2-digit' 
                });

                // 2. Precise Color Logic based on Supervisor status words
                let color = "#00f2ff"; // Default Cyan (ECHO branding)

                const msg = data.message.toUpperCase();
                
                if (msg.includes("CRITICAL")) {
                    color = "#ef4444"; // Vivid Red for Emergencies
                } else if (msg.includes("HOT")) {
                    color = "#f59e0b"; // Warning Amber/Orange
                } else if (msg.includes("OPTIMAL") || msg.includes("CLIMATE STABLE")) {
                    color = "#10b981"; // Success Green
                }

                // 3. Append to console with the realistic formatting
                consoleEl.innerHTML += `<br>[${timestamp}] > <span style="color: ${color}">${data.message}</span>`;
                
                // Keep the latest logs visible
                consoleEl.scrollTop = consoleEl.scrollHeight;
            }
        });
}

function setBatteryUI(percent) {
    const fill = document.getElementById("battery-fill");
    const text = document.getElementById("battery-text");
    const status = document.getElementById("battery-status");

    if (percent === null || percent === undefined) {
        text.textContent = "--%";
        return;
    }

    const p = Math.max(0, Math.min(100, Number(percent)));
    text.textContent = `${p.toFixed(0)}%`;
    fill.style.width = `${p}%`;

    // Fetch full status to check if we are charging
    fetch("/status")
        .then(res => res.json())
        .then(data => {
            if (data.mission_mode === "DOCKING" && data.state === "FINISHED") {
                status.textContent = p < 100 ? "⚡ Charging..." : "✅ Fully Charged";
                fill.classList.add("charging-animation"); // Optional: add a pulse CSS class
            } else {
                fill.classList.remove("charging-animation");
                if (p < 20) status.textContent = "Low battery - auto-docking triggered";
                else if (p < 50) status.textContent = "Battery moderate";
                else status.textContent = "Battery healthy";
            }
        });

    // Color logic
    if (p < 20) fill.style.background = "rgba(239, 68, 68, 0.9)";
    else if (p < 50) fill.style.background = "rgba(245, 158, 11, 0.9)";
    else fill.style.background = "rgba(16, 185, 129, 0.9)";
}

function updateBatteryStatus() {
    fetch("/get_battery")
        .then(res => res.json())
        .then(data => setBatteryUI(data.battery))
        .catch(() => setBatteryUI(null));
}

function sendDockCommand() {
    const statusEl = document.getElementById("status");
    const button = document.querySelector(".btn-dock");

    // 1. Pre-check: Is the robot already docking or docked?
    fetch("/status")
        .then(res => res.json())
        .then(data => {
            if (data.mission_mode === "DOCKING") {
                if (data.state === "FINISHED") {
                    statusEl.innerHTML = "ℹ️ Robot is already at the dock.";
                } else {
                    statusEl.innerHTML = "ℹ️ Robot is already heading to the dock.";
                }
                statusEl.className = "status-success";
                return; // Exit here, no need to send another MQTT command
            }

            // 2. If not already docking, proceed with the command
            executeDockRequest(button, statusEl);
        })
        .catch(() => {
            // If status check fails, try sending the command anyway as a backup
            executeDockRequest(button, statusEl);
        });
}

function executeDockRequest(button, statusEl) {
    // Show loading state
    if (button) {
        button.style.opacity = "0.7";
        button.style.pointerEvents = "none";
    }
    if (statusEl) {
        statusEl.innerHTML = '<div class="loading-spinner"></div>Initiating docking sequence...';
        statusEl.className = "status-loading";
    }

    fetch("/dock", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}) 
    })
    .then(res => res.json())
    .then(data => {
        if (statusEl) {
            statusEl.innerHTML = "🔌 " + data.status + " (Auto-docking activated)";
            statusEl.className = "status-success";
        }
    })
    .catch((error) => {
        if (statusEl) {
            statusEl.innerHTML = "❌ Failed to send dock command.";
            statusEl.className = "status-failure";
        }
    })
    .finally(() => {
        // Reset button state
        if (button) {
            setTimeout(() => {
                button.style.opacity = "1";
                button.style.pointerEvents = "auto";
            }, 1200);
        }
    });
}
// Check for new robot messages every 1 second
setInterval(updateRobotResponses, 1000);
setInterval(updateBatteryStatus, 1000);
