
"""
gps_reader.py - Neuro Vision Assist

Reads live GPS data from Neo-6M via UART.
Parses RMC (position/speed) and GGA (fix quality/satellites) NMEA sentences.
Supports both GPS ($GP prefix) and multi-GNSS ($GN prefix) talker IDs.

Wiring:
  VCC -> Pin 4  (5V)
  GND -> Pin 14 (GND)
  TX  -> Pin 10 (GPIO15 / UART RX)
  RX  -> Pin 8  (GPIO14 / UART TX)

Serial Device Detection:
  /dev/serial0 -> /dev/ttyAMA0 -> /dev/ttyS0

Usage:
    python3 gps_reader.py
"""

import os
import time
import serial
import pynmea2

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, Tuple

from config import GPS_PORT, GPS_BAUD


@dataclass(frozen=True)
class GPSFix:
    latitude: Optional[float]
    longitude: Optional[float]
    speed_kmh: Optional[float]
    timestamp_utc: Optional[datetime]
    valid: bool
    received_at_monotonic: float = 0.0
    fix_quality: Optional[int] = None
    satellites: Optional[int] = None
    hdop: Optional[float] = None
    accuracy_m: Optional[float] = None
    bearing_deg: Optional[float] = None


# --------------------------------------------------
# GPS SERIAL PORT DETECTION
# --------------------------------------------------

def _detect_gps_port(preferred_port: str) -> Optional[str]:

    candidates = [
        preferred_port,
        "/dev/serial0",
        "/dev/ttyAMA0",
        "/dev/ttyS0",
    ]

    checked = set()

    for port in candidates:

        if not port or port in checked:
            continue

        checked.add(port)

        if not os.path.exists(port):
            continue

        try:
            test_ser = serial.Serial(
                port,
                baudrate=GPS_BAUD,
                timeout=0.1
            )

            test_ser.close()
            return port

        except (serial.SerialException, OSError):
            continue

    return None


# --------------------------------------------------
# INITIALIZE GPS
# --------------------------------------------------

def init_gps(
    gps_port: Optional[str] = None
) -> Tuple[Optional[serial.Serial], Optional[str]]:

    if gps_port is None:
        gps_port = GPS_PORT

    detected_port = _detect_gps_port(gps_port)

    if detected_port is None:

        print("[ERROR] No accessible GPS serial port found.")

        print("Checked:")
        print(" ", gps_port)
        print("  /dev/serial0")
        print("  /dev/ttyAMA0")
        print("  /dev/ttyS0")

        print("\nCheck the following:")
        print("1. GPS module power supply.")
        print("2. GPS TX connected to Raspberry Pi RX.")
        print("3. UART enabled using raspi-config.")
        print("4. Serial login shell disabled.")
        print("5. User has dialout permissions.")

        return None, None

    try:

        ser = serial.Serial(
            detected_port,
            baudrate=GPS_BAUD,
            timeout=1
        )

        print(
            "[OK] GPS serial opened on "
            f"{detected_port} at {GPS_BAUD} baud"
        )

        return ser, detected_port

    except (serial.SerialException, OSError) as e:

        print(f"[ERROR] Cannot open GPS port: {e}")

        return None, None


# --------------------------------------------------
# NMEA SENTENCE PARSER
# --------------------------------------------------

def _parse_nmea_sentence(line: str) -> Optional[dict]:

    line = line.strip()

    if not line:
        return None

    try:

        msg = pynmea2.parse(line)

        return {
            "sentence_type": msg.sentence_type,
            "talker_id": getattr(msg, "talker", None),
            "raw": msg,
            "line": line,
        }

    except (
        pynmea2.ParseError,
        AttributeError,
        ValueError,
        TypeError
    ):

        return None


# --------------------------------------------------
# READ GPS FIX
# --------------------------------------------------

def get_gps_fix(ser) -> GPSFix:

    latitude = None
    longitude = None
    speed_kmh = None
    timestamp_utc = None
    bearing_deg = None

    fix_quality = None
    satellites = None
    hdop = None

    rmc_valid = False
    gga_valid = False

    # Read a limited number of sentences per call.
    for _ in range(50):

        try:

            raw_line = ser.readline()

            if not raw_line:
                continue

            line = raw_line.decode(
                "ascii",
                errors="replace"
            ).strip()

            parsed = _parse_nmea_sentence(line)

            if parsed is None:
                continue

            msg = parsed["raw"]
            sentence_type = parsed["sentence_type"]

            # --------------------------------------
            # RMC: POSITION, SPEED, DATE AND TIME
            # --------------------------------------

            if sentence_type == "RMC":

                status = getattr(msg, "status", None)

                if status != "A":

                    rmc_valid = False
                    continue

                try:

                    lat = getattr(msg, "latitude", None)
                    lon = getattr(msg, "longitude", None)

                    if lat is None or lon is None:
                        rmc_valid = False
                        continue

                    latitude = round(float(lat), 6)
                    longitude = round(float(lon), 6)

                    rmc_valid = True

                    # Speed in knots -> km/h
                    speed = getattr(
                        msg,
                        "spd_over_grnd",
                        None
                    )

                    if speed not in (None, ""):
                        speed_kmh = round(
                            float(speed) * 1.852,
                            2
                        )

                    # Bearing
                    bearing = getattr(
                        msg,
                        "true_course",
                        None
                    )

                    if bearing not in (None, ""):
                        bearing_deg = float(bearing)

                    # UTC timestamp
                    date = getattr(msg, "datestamp", None)
                    gps_time = getattr(msg, "timestamp", None)

                    if date and gps_time:

                        timestamp_utc = datetime.combine(
                            date,
                            gps_time,
                            tzinfo=timezone.utc
                        )

                except (ValueError, TypeError, AttributeError):

                    rmc_valid = False

            # --------------------------------------
            # GGA: FIX QUALITY AND SATELLITES
            # --------------------------------------

            elif sentence_type == "GGA":

                try:

                    quality = getattr(
                        msg,
                        "gps_qual",
                        None
                    )

                    if quality not in (None, ""):
                        fix_quality = int(quality)

                    sats = getattr(
                        msg,
                        "num_sats",
                        None
                    )

                    if sats not in (None, ""):
                        satellites = int(sats)

                    dilution = getattr(
                        msg,
                        "horizontal_dil",
                        None
                    )

                    if dilution not in (None, ""):
                        hdop = float(dilution)

                    gga_valid = (
                        fix_quality is not None
                        and fix_quality > 0
                    )

                except (ValueError, TypeError, AttributeError):

                    gga_valid = False

        except (serial.SerialException, OSError) as e:

            print(f"[GPS SERIAL ERROR] {e}")
            break

    # --------------------------------------
    # FINAL GPS VALIDITY
    # --------------------------------------

    # RMC must contain a valid position.
    # If GGA data is available, its fix quality
    # must also indicate a valid fix.

    final_valid = (
        rmc_valid
        and latitude is not None
        and longitude is not None
        and (fix_quality is None or fix_quality > 0)
    )

    return GPSFix(
        latitude=latitude,
        longitude=longitude,
        speed_kmh=speed_kmh,
        timestamp_utc=timestamp_utc,
        valid=final_valid,
        received_at_monotonic=time.monotonic(),
        fix_quality=fix_quality,
        satellites=satellites,
        hdop=hdop,
        accuracy_m=None,
        bearing_deg=bearing_deg,
    )


# --------------------------------------------------
# BACKWARD COMPATIBILITY
# --------------------------------------------------

def get_gps_data(ser) -> dict:

    fix = get_gps_fix(ser)

    return {
        "lat": fix.latitude,
        "lon": fix.longitude,
        "speed_kmh": fix.speed_kmh,
        "timestamp_utc": fix.timestamp_utc,
        "valid": fix.valid,
        "fix_quality": fix.fix_quality,
        "satellites": fix.satellites,
        "hdop": fix.hdop,
    }


# --------------------------------------------------
# STANDALONE GPS TEST
# --------------------------------------------------

if __name__ == "__main__":

    ser, port = init_gps()

    if ser is None:
        exit(1)

    print(
        f"\n[INFO] Waiting for GPS fix on {port} "
        f"at {GPS_BAUD} baud..."
    )

    print("[INFO] GPS may take 30-90 seconds outdoors.")
    print("[INFO] Press Ctrl+C to stop.\n")

    try:

        while True:

            fix = get_gps_fix(ser)

            if fix.valid:

                print("[GPS FIX]")

                print(f"  Latitude:    {fix.latitude}")
                print(f"  Longitude:   {fix.longitude}")
                print(f"  Satellites:  {fix.satellites}")
                print(f"  HDOP:        {fix.hdop}")
                print(f"  Fix Quality: {fix.fix_quality}")
                print(f"  Speed:       {fix.speed_kmh} km/h")
                print(f"  Bearing:     {fix.bearing_deg}")
                print(f"  UTC Time:    {fix.timestamp_utc}")

            else:

                print("[GPS] Waiting for valid fix...")

                if fix.satellites is not None:

                    print(
                        f"  Satellites detected: {fix.satellites}"
                    )

                if fix.fix_quality == 0:

                    print("  No GPS fix available.")

            print()

            time.sleep(2)

    except KeyboardInterrupt:

        print("\n[OK] GPS test stopped.")

    finally:

        if ser and ser.is_open:
            ser.close()

        print("[OK] GPS serial connection closed.")
