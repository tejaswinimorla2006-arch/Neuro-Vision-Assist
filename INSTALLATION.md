"""
INSTALLATION.md - Neuro Vision Assist
Complete software setup guide for Raspberry Pi 4
"""

# ═══════════════════════════════════════════════════════════════════════════════
# ARCHITECTURE OVERVIEW
# ═══════════════════════════════════════════════════════════════════════════════

## Communication Flow (HTTP)

```
Raspberry Pi                        Android Phone
     │                                    │
     │  1. Voice command captured          │
     │     (laptop mic via audio_bridge)   │
     │                                    │
     │── POST /navigate ─────────────────▶│  Fills locations, calculates
     │                                    │  route, starts navigation
     │◀─── POST /nav ─────────────────────│  Sends live navigation events
     │  Pi relays events on GET /events    │
     │  Speaks instruction via earbuds    │
     │  Displays in terminal              │
```

**Android owns route calculation and navigation state.**
- Pi captures one voice response through the laptop and validates the source and destination against the floor map.
- Pi sends both locations to Android's `POST /navigate` endpoint on port 8080.
- Android confirms a non-empty route and successful navigation startup in its HTTP response.
- Android sends live route events to Pi `POST /nav` on port 8765. The Pi relays them on its local SSE endpoint, `GET /events`.
- Pi displays and speaks navigation instructions through the laptop audio client.

## Ports
| Port | Direction | Purpose |
|------|-----------|---------|
| 8080 | Phone → receives from Pi | Phone HTTP server (`AppHttpServer`) |
| 8765 | Pi → receives from Phone | Pi HTTP server (`run_indoor_nav.py`); legacy `phone_gps_server.py` uses it only in separate GPS mode |
| 5006 | Pi → receives from Laptop | Audio bridge (`audio_bridge.py`), started by `run_indoor_nav.py` in full mode |

# ═══════════════════════════════════════════════════════════════════════════════
# STEP 1: RASPBERRY PI OS SETUP
# ═══════════════════════════════════════════════════════════════════════════════

1. Flash Raspberry Pi OS (64-bit, Lite or Desktop) to microSD
   - Use Raspberry Pi Imager: https://www.raspberrypi.com/software/
   - Enable SSH in advanced settings if headless

2. Boot Pi and update system:
   ```bash
   sudo apt update && sudo apt upgrade -y
   ```

# ═══════════════════════════════════════════════════════════════════════════════
# STEP 2: ENABLE HARDWARE INTERFACES
# ═══════════════════════════════════════════════════════════════════════════════

Enable Camera and I2C:
```bash
sudo raspi-config
```
Navigate:
  - Interface Options → Camera → Enable
  - Interface Options → I2C → Enable

Reboot:
```bash
sudo reboot
```

Verify after reboot:
```bash
vcgencmd get_camera          # Should show: supported=1 detected=1
sudo i2cdetect -y 1          # Should show 0x68 (IMU address)
```

# ═══════════════════════════════════════════════════════════════════════════════
# STEP 3: INSTALL SYSTEM DEPENDENCIES
# ═══════════════════════════════════════════════════════════════════════════════

```bash
sudo apt install -y \
    python3-pip \
    python3-opencv \
    i2c-tools \
    python3-smbus \
    portaudio19-dev \
    libatlas-base-dev \
    libopenblas-dev \
    libjpeg-dev \
    libpng-dev \
    libtiff-dev
```

# ═══════════════════════════════════════════════════════════════════════════════
# STEP 4: INSTALL PYTHON LIBRARIES
# ═══════════════════════════════════════════════════════════════════════════════

From the repository root, install the Raspberry Pi requirements in the existing
Python 3.9 virtual environment:
```bash
cd raspberry_pi
source venv/bin/activate
python -m pip install -r ../requirements_pi.txt
```

This includes Flask for the phone GPS server, voice-recognition/audio packages,
and compatible versions used by the rest of the Pi application. PyAudio may
need the PortAudio development package installed above to build on the Pi.

# ═══════════════════════════════════════════════════════════════════════════════
# STEP 5: PERFORMANCE OPTIMIZATIONS (OPTIONAL BUT RECOMMENDED)
# ═══════════════════════════════════════════════════════════════════════════════

1. Increase GPU memory for camera:
   ```bash
   sudo nano /boot/config.txt
   ```
   Add:
   ```
   gpu_mem=256
   ```

2. Overclock (optional, requires active cooling):
   ```bash
   sudo nano /boot/config.txt
   ```
   Add:
   ```
   over_voltage=6
   arm_freq=2000
   ```

Reboot after changes:
```bash
sudo reboot
```

# ═══════════════════════════════════════════════════════════════════════════════
# STEP 6: VERIFY INSTALLATION
# ═══════════════════════════════════════════════════════════════════════════════

Test each module individually:

1. Camera:
   ```bash
   python3 camera_test.py
   ```
   Expected: Live video feed, FPS counter

2. IMU:
   ```bash
   python3 imu_reader.py
   ```
   Expected: Pitch/Roll/Yaw readings updating every 0.5s

3. Phone GPS:
   ```bash
   python3 phone_gps_server.py
   ```
   On the phone, open `https://<PI_IP>:8765/`, accept the server certificate,
   and allow location access. This legacy GPS mode owns port 8765; stop it
   before starting `run_indoor_nav.py`.

4. Object Detection:
   ```bash
   python3 object_detector.py
   ```
   Expected: Bounding boxes on detected objects

# ═══════════════════════════════════════════════════════════════════════════════
# STEP 7: RUN FULL SYSTEM
# ═══════════════════════════════════════════════════════════════════════════════

## Option A — Fully Automatic (voice command drives everything)

### Step 1 — Laptop (audio bridge):
```bash
python3 laptop/audio_client.py --pi-host <PI_IP>
```
The microphone is calibrated at startup. Speech recognition defaults to Indian
English and retries unclear speech with US English; override the locale with
`--language en-US` if appropriate. Wait until the spoken prompt finishes before
answering. If the wrong microphone is selected, run
`python3 laptop/audio_client.py --list-mics`, then restart with
`--mic-index <INDEX>`. Test capture before connecting to the Pi:
```bash
python3 laptop/audio_client.py --mic-test --mic-index <INDEX>
```
The client logs captured audio RMS and recognized text, and sends the recognized
text over port 5006.

### Step 2 — Raspberry Pi (voice input + Android HTTP link):
```bash
cd raspberry_pi
python3 run_indoor_nav.py --phone-ip <PHONE_IP>
```

### Step 3 — Android Phone:
1. Open **Neuro Vision Assist** and keep it open.
2. In **Debug/Pi**, enter the Raspberry Pi's IP address and port `8765`, then tap **Save & Test**.
3. Confirm **Connected** and keep the app open. When prompted, say both locations in one response, for example: "I am at Student Lounge and want to go to LH 206."
---

## Option B — Android curl/SSE voice navigation

This alternate mode uses Android's `/events` SSE stream on port 8080. Do not run it at the same time as Option A. It does not start a Pi HTTP server on port 8765.

1. On the laptop, start the audio client:
   ```bash
   python3 laptop/audio_client.py --pi-host <PI_IP>
   ```
2. In a Pi terminal:
   ```bash
   cd raspberry_pi
   python3 audio_bridge.py
   ```
3. In a second Pi terminal, start the alternate voice navigation client:
   ```bash
   cd raspberry_pi
   python3 curl_nav_client.py --phone-ip <PHONE_IP> --phone-port 8080
   ```
4. Open the Android app and keep its phone HTTP server running.

The bridge process is the only owner of port 5006 in this mode. The curl
client connects through it and does not start another listener.

## Option C — Manual curl test (no voice required)

Send navigation commands directly from the Pi terminal:

```bash
PHONE_IP=<PHONE_IP>
PORT=8080

# Start navigation (auto-enters locations, calculates route, starts nav)
curl -X POST http://$PHONE_IP:$PORT/navigate \
     -H "Content-Type: application/json" \
     -d '{"start": "Student Lounge", "destination": "LH-206"}'

# For Option A, inspect the Pi SSE relay (keep terminal open)
curl -N http://127.0.0.1:8765/events

# Check current status
curl http://$PHONE_IP:$PORT/status

# Pause / resume / cancel
curl -X POST http://$PHONE_IP:$PORT/pause_navigation
curl -X POST http://$PHONE_IP:$PORT/resume_navigation
curl -X POST http://$PHONE_IP:$PORT/cancel_navigation
```

# ═══════════════════════════════════════════════════════════════════════════════
# TROUBLESHOOTING
# ═══════════════════════════════════════════════════════════════════════════════

Camera not found:
  - Check CSI ribbon cable is fully seated (blue side toward HDMI)
  - Run: vcgencmd get_camera
  - Try: sudo modprobe bcm2835-v4l2

IMU not detected:
  - Run: sudo i2cdetect -y 1
  - If empty, check wiring (SDA/SCL often swapped)
  - If shows 0x69 instead of 0x68, AD0 pin is floating (connect to GND)

Phone GPS no data:
  - Keep phone_gps_server.py running and connect the phone to the same network
  - Open https://<PI_IP>:8765/ and allow location access in the browser
  - Confirm the phone has a GPS fix and acceptable location accuracy

Low FPS (<5):
  - Lower FRAME_WIDTH/FRAME_HEIGHT in config.py
  - Set SHOW_PREVIEW = False if running headless
  - Increase gpu_mem in /boot/config.txt

Socket connection refused:
  - Verify laptop and Pi are on same Wi-Fi network
  - Check LAPTOP_IP in config.py matches: ip addr show (Linux) or ipconfig (Windows)
  - Ensure voice_receiver.py is running first
