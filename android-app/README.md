# Neuro Vision Assist Phone

The app provides a static indoor route planner and phone-sensor-based navigation. In full Raspberry Pi mode, the Pi sends the recognized start and destination to the app over HTTP; the app fills the route fields, calculates a route from its built-in floor graph, starts navigation, and sends live route events back to the Pi. The Pi displays and speaks the instructions through the laptop audio client.

Navigation progress is estimated from phone movement and compass sensors against the static map. ARCore pose is session-relative and is not used as a globally accurate indoor location. The phone also provides a separate HTTP/SSE interface on port 8080; the full Pi mode uses the Pi's HTTP server on port 8765.

## Requirements

- Android Studio with Android SDK Platform 35 and Build Tools installed.
- JDK 17 (Android Studio's bundled JDK is suitable).
- Internet access for the first Gradle wrapper and dependency download.
- A physical ARCore-supported Android phone with Google Play Services for AR. An emulator is not a substitute for verifying phone sensors and camera tracking.

## Run

1. In Android Studio, choose **Open** and select this `android-app` directory.
2. Accept the Gradle sync and install any requested Android SDK components. Set the Gradle JDK to Android Studio's bundled JDK 17 if prompted.
3. Connect an ARCore-supported phone with USB debugging enabled; accept its USB debugging prompt.
4. Select the phone in Android Studio's device selector and run the `app` configuration.
5. Grant requested permissions. Keep the app open during navigation.

To build and install from a terminal with JDK 17, Android SDK Platform 35, and `adb` configured:

```sh
cd android-app
./gradlew :app:installDebug
```

Then launch **Neuro Vision Assist** from the phone's app launcher.

## Verify Pi-driven indoor navigation

1. Connect the Pi and phone to the same Wi-Fi network. Start the laptop audio client and `raspberry_pi/run_indoor_nav.py --phone-ip <PHONE_IP>`.
2. In the app's **Debug/Pi** tab, enter the Pi's IP address and port `8765`, then tap **Save & Test**. Confirm the status is **Connected**.
3. When prompted, speak your current location and destination in one response. The **Route** tab should show both values, calculate a route, and start navigation without tapping the route buttons.
4. Confirm the Pi terminal prints the route summary and each live instruction, and the laptop client speaks those instructions. Phone movement advances the route estimate; tap pause or cancel in the app as needed.

The Pi POSTs `/navigate` to the phone on port 8080. Android calculates the route and only returns success when navigation is active. Android POSTs live events to the Pi on port 8765; the Pi relays them through its local SSE endpoint at `http://127.0.0.1:8765/events`. Do not run `phone_gps_server.py` at the same time because it also uses port 8765.

## Verify phone sensors and ARCore

1. With tracking started, point the top of the phone in a known direction and rotate it slowly. The magnetic heading should change; nearby magnets and metal can disturb it.
2. Walk a few steps forward and side-to-side while keeping the camera aimed at a textured indoor scene. ARCore should report `TRACKING`, and one or more session-relative X/Y/Z values should change in metres.
3. Cover the camera or move into a featureless/dark scene. ARCore may become `PAUSED` or otherwise lose tracking; coordinates should then display as unavailable rather than pretending to be a valid tracked pose.
4. Confirm the three sensor readouts change as the phone moves, and that Android speaks "Phone navigation tracking started." after a successful start.
5. Tap **Stop Tracking**. The camera closes and live values clear.

ARCore pose is relative to a temporary session origin, can drift, and resets with a new session. It is not a mapped floor coordinate or a globally accurate indoor position. Compass heading is magnetic, depends on sensor quality/calibration, and is not fused with the AR pose in this phase.