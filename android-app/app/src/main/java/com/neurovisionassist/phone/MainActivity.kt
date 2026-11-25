package com.neurovisionassist.phone

import android.Manifest
import android.content.pm.PackageManager
import android.opengl.GLSurfaceView
import android.os.Build
import android.os.Bundle
import android.speech.tts.TextToSpeech
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.mutableStateOf
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import com.google.ar.core.ArCoreApk
import com.google.ar.core.Config
import com.google.ar.core.Session
import com.google.ar.core.exceptions.UnavailableApkTooOldException
import com.google.ar.core.exceptions.UnavailableArcoreNotInstalledException
import com.google.ar.core.exceptions.UnavailableDeviceNotCompatibleException
import com.google.ar.core.exceptions.UnavailableException
import com.google.ar.core.exceptions.UnavailableSdkTooOldException
import com.google.ar.core.exceptions.UnavailableUserDeclinedInstallationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import org.json.JSONObject
import java.util.LinkedHashSet
import java.util.Locale
import java.util.UUID

class MainActivity : ComponentActivity() {
    private val uiState = mutableStateOf(TrackingUiState())
    private var arSession: Session? = null
    private var cameraView: GLSurfaceView? = null
    private var httpServer: AppHttpServer? = null
    private lateinit var movementDetector: StepAndMovementDetector
    private lateinit var waypointTracker: AutomaticWaypointTracker
    private lateinit var piCommunicator: PiCommunicator
    private var sensorTracker: PhoneSensorTracker? = null
    private var tts: TextToSpeech? = null
    private var ttsReady = false
    private var pendingSpeech = false
    private var activityResumed = false
    private var pendingNavigationStart = false
    private var userRequestedArInstall = true
    private var arInstallPromptShown = false
    private var isArSupported: Boolean? = null
    private val handledPiCommandIds = LinkedHashSet<String>()

    private val cameraPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        if (granted) {
            checkArSupport()
        } else {
            startSensorOnlyMode("Camera permission denied. Operating in sensor-only mode.")
        }
    }

    private val activityRecognitionPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        if (granted) {
            startPhoneSensors()
            if (pendingNavigationStart) {
                pendingNavigationStart = false
                beginNavigation()
            }
        } else {
            pendingNavigationStart = false
            updateState {
                copy(sensorStatus = "Phone step counter permission denied; navigation distance is unavailable.")
            }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        piCommunicator = PiCommunicator(
            lifecycleScope,
            { _, statusText, lastSent, lastResp ->
                updateState {
                    copy(
                        routePlanner = routePlanner.copy(
                            piConnectionStatus = statusText,
                            lastSentMessage = lastSent,
                            lastPiResponse = lastResp,
                        ),
                    )
                }
            },
            ::sendNavigationSnapshot,
        )

        waypointTracker = AutomaticWaypointTracker(::updateState, ::onLocalSpeakInstruction) { payload ->
            sendEventToPi(payload)
        }

        movementDetector = StepAndMovementDetector(::updateState) { stepLength ->
            waypointTracker.processStep(stepLength, uiState.value)
        }

        sensorTracker = PhoneSensorTracker(this, { transform ->
            val oldHeading = uiState.value.headingDegrees
            updateState(transform)
            val newHeading = uiState.value.headingDegrees
            if (newHeading != null && newHeading != oldHeading) {
                val calHeading = (newHeading + uiState.value.routePlanner.mapHeadingOffsetDegrees + 360f) % 360f
                waypointTracker.checkHeadingAndRoute(calHeading, uiState.value)
            }
        }, movementDetector)

        tts = TextToSpeech(this) { result ->
            ttsReady = result == TextToSpeech.SUCCESS
            if (ttsReady && pendingSpeech) speakTrackingStarted()
        }

        runCatching {
            ArCoreApk.getInstance().checkAvailabilityAsync(this) { availability ->
                if (isFinishing || isDestroyed) return@checkAvailabilityAsync
                val supported = availability.isSupported
                isArSupported = supported
                if (!supported) {
                    updateState {
                        copy(
                            arTrackingState = "Unsupported — Sensor-only mode",
                            message = "ARCore is not supported on this device. App will run in sensor-only mode.",
                        )
                    }
                }
            }
        }

        setContent {
            MainAppContainer(
                state = uiState.value,
                cameraView = cameraView,
                onSelectTab = { tab -> updateState { copy(selectedTab = tab) } },
                onStartTracking = ::startTracking,
                onStopTracking = ::stopTracking,
                onStartMovementTest = ::startMovementTest,
                onStopMovementTest = ::stopMovementTest,
                onResetMovementTest = ::resetMovementTest,
                onSelectStartLocation = { id -> updateState { copy(routePlanner = routePlanner.copy(selectedStartNodeId = id)) } },
                onSelectDestination = { id -> updateState { copy(routePlanner = routePlanner.copy(selectedDestNodeId = id)) } },
                onCalculateRoute = ::calculateRoute,
                onStartNavigation = ::startNavigation,
                onPauseNavigation = ::pauseNavigation,
                onResumeNavigation = ::resumeNavigation,
                onCancelNavigation = ::cancelNavigation,
                onUpdatePiConfig = ::updatePiConfig,
                onTestPiConnection = ::testPiConnection,
            )
        }

        val localIp = AppHttpServer.getLocalIpAddress()
        updateState { copy(routePlanner = routePlanner.copy(phoneIpAddress = localIp, phoneServerPort = 8080)) }

        startHttpServer()
        startPiCommandPolling()
    }

    override fun onResume() {
        super.onResume()
        activityResumed = true
        if (arInstallPromptShown) {
            arInstallPromptShown = false
            createArSession()
            return
        }
        if (uiState.value.isTracking || uiState.value.movementTest.isTesting || uiState.value.routePlanner.isNavigating) {
            val session = arSession
            if (session != null) {
                resumeTracking(session)
            } else {
                startPhoneSensors()
            }
        }
    }

    override fun onPause() {
        activityResumed = false
        cameraView?.onPause()
        if (!uiState.value.routePlanner.isNavigating) sensorTracker?.stop()
        runCatching { arSession?.pause() }
        super.onPause()
    }

    override fun onDestroy() {
        cameraView?.onPause()
        cameraView = null
        sensorTracker?.stop()
        piCommunicator.close()
        httpServer?.stop()
        httpServer = null
        arSession?.close()
        arSession = null
        tts?.stop()
        tts?.shutdown()
        tts = null
        super.onDestroy()
    }

    private fun startTracking() {
        if (uiState.value.isTracking) return

        if (arSession != null) {
            resumeTracking(arSession!!)
            return
        }

        if (isArSupported == false) {
            startSensorOnlyMode("Running in sensor-only mode.")
            return
        }

        updateState {
            copy(status = "Checking camera access", arTrackingState = "Checking", message = null)
        }

        if (ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            cameraPermissionLauncher.launch(Manifest.permission.CAMERA)
            return
        }

        checkArSupport()
    }

    private fun startMovementTest() {
        startPhoneSensors(requestPermission = true)
        movementDetector.startTest()
        updateState {
            copy(
                status = "Movement Test active",
                isTracking = true,
            )
        }
    }

    private fun stopMovementTest() {
        movementDetector.stopTest()
    }

    private fun resetMovementTest() {
        movementDetector.resetTest()
    }

    private fun calculateRoute() {
        val startId = uiState.value.routePlanner.selectedStartNodeId
        val destId = uiState.value.routePlanner.selectedDestNodeId
        val route = IndoorMapRepository.calculateShortestPath(startId, destId)
        val routeId = route?.let { UUID.randomUUID().toString() }
        updateState {
            copy(
                routePlanner = routePlanner.copy(
                    calculatedRoute = route,
                    routeId = routeId,
                    isNavigating = false,
                    isPaused = false,
                    currentStepIndex = 0,
                    distanceWalkedOnCurrentStep = 0f,
                    remainingRouteDistanceMeters = route?.totalDistanceMeters ?: 0f,
                    expectedHeadingDegrees = route?.steps?.firstOrNull()?.headingDegrees,
                    offRouteWarning = null,
                ),
            )
        }
        if (route != null && routeId != null) {
            val planner = uiState.value.routePlanner
            piCommunicator.sendRouteReady(planner.piHost, planner.piPort, route, routeId)
        } else {
            sendEventToPi(
                NavigationPayload(
                    type = "ROUTE_ERROR",
                    instruction = "Android could not calculate a route from $startId to $destId.",
                ),
            )
        }
    }

    private fun startNavigation() {
        if (uiState.value.routePlanner.isNavigating) return
        val route = uiState.value.routePlanner.calculatedRoute ?: return
        if (
            Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.ACTIVITY_RECOGNITION) != PackageManager.PERMISSION_GRANTED
        ) {
            pendingNavigationStart = true
            activityRecognitionPermissionLauncher.launch(Manifest.permission.ACTIVITY_RECOGNITION)
            return
        }
        beginNavigation()
    }

    private fun beginNavigation() {
        val route = uiState.value.routePlanner.calculatedRoute ?: return
        startPhoneSensors()
        movementDetector.startTest()

        val firstStep = route.steps.firstOrNull()
        val firstInstruction = firstStep?.instruction

        updateState {
            copy(
                routePlanner = routePlanner.copy(
                    isNavigating = true,
                    isPaused = false,
                    currentStepIndex = 0,
                    distanceWalkedOnCurrentStep = 0f,
                    remainingRouteDistanceMeters = route.totalDistanceMeters,
                    expectedHeadingDegrees = firstStep?.headingDegrees,
                    offRouteWarning = null,
                ),
            )
        }

        // Send NAVIGATION_STARTED and first NAVIGATION_INSTRUCTION event to Pi
        val speechText = firstInstruction?.replace("\n", " ") ?: "Starting navigation."
        val payload = NavigationPayload(
            type = "NAVIGATION_STARTED",
            instruction = speechText,
            distanceRemainingMeters = route.totalDistanceMeters,
            currentLocation = route.startNode.name,
            nextLocation = firstStep?.targetNodeName ?: route.destinationNode.name,
            heading = uiState.value.headingDegrees,
            expectedHeading = firstStep?.headingDegrees,
            routeId = uiState.value.routePlanner.routeId,
            currentStepIndex = 0,
            distanceWalkedOnCurrentStep = 0f,
            travelledDistanceMeters = 0f,
            isNavigating = true,
            isPaused = false,
        )
        sendEventToPi(payload)
    }

    private fun pauseNavigation() {
        updateState {
            copy(
                routePlanner = routePlanner.copy(
                    isPaused = true,
                ),
            )
        }
        val route = uiState.value.routePlanner.calculatedRoute
        sendEventToPi(
            NavigationPayload(
                type = "NAVIGATION_PAUSED",
                instruction = "Navigation paused.",
                distanceRemainingMeters = uiState.value.routePlanner.remainingRouteDistanceMeters,
                currentLocation = route?.startNode?.name ?: "",
                nextLocation = route?.destinationNode?.name ?: "",
                heading = uiState.value.headingDegrees,
                routeId = uiState.value.routePlanner.routeId,
                currentStepIndex = uiState.value.routePlanner.currentStepIndex,
                distanceWalkedOnCurrentStep = uiState.value.routePlanner.distanceWalkedOnCurrentStep,
                travelledDistanceMeters = route?.totalDistanceMeters?.minus(uiState.value.routePlanner.remainingRouteDistanceMeters),
                isNavigating = true,
                isPaused = true,
            ),
        )
    }

    private fun resumeNavigation() {
        updateState {
            copy(
                routePlanner = routePlanner.copy(
                    isPaused = false,
                ),
            )
        }
        val route = uiState.value.routePlanner.calculatedRoute
        val currentStep = route?.steps?.getOrNull(uiState.value.routePlanner.currentStepIndex)
        val instruction = currentStep?.instruction?.replace("\n", " ") ?: "Navigation resumed."

        sendEventToPi(
            NavigationPayload(
                type = "NAVIGATION_RESUMED",
                instruction = instruction,
                distanceRemainingMeters = uiState.value.routePlanner.remainingRouteDistanceMeters,
                currentLocation = currentStep?.targetNodeName ?: route?.startNode?.name ?: "",
                nextLocation = route?.steps?.getOrNull(uiState.value.routePlanner.currentStepIndex + 1)?.targetNodeName
                    ?: route?.destinationNode?.name
                    ?: "",
                heading = uiState.value.headingDegrees,
                routeId = uiState.value.routePlanner.routeId,
                currentStepIndex = uiState.value.routePlanner.currentStepIndex,
                distanceWalkedOnCurrentStep = uiState.value.routePlanner.distanceWalkedOnCurrentStep,
                travelledDistanceMeters = route?.totalDistanceMeters?.minus(uiState.value.routePlanner.remainingRouteDistanceMeters),
                isNavigating = true,
                isPaused = false,
            ),
        )
    }

    private fun cancelNavigation() {
        val route = uiState.value.routePlanner.calculatedRoute
        updateState {
            copy(
                routePlanner = routePlanner.copy(
                    isNavigating = false,
                    isPaused = false,
                    currentStepIndex = 0,
                    distanceWalkedOnCurrentStep = 0f,
                    offRouteWarning = null,
                ),
            )
        }
        sendEventToPi(
            NavigationPayload(
                type = "NAVIGATION_CANCELLED",
                instruction = "Navigation cancelled.",
                distanceRemainingMeters = 0f,
                currentLocation = route?.startNode?.name ?: "",
                nextLocation = "",
                heading = uiState.value.headingDegrees,
                routeId = uiState.value.routePlanner.routeId,
                currentStepIndex = uiState.value.routePlanner.currentStepIndex,
                isNavigating = false,
                isPaused = false,
            ),
        )
    }

    private fun startPiCommandPolling() {
        lifecycleScope.launch {
            while (isActive) {
                delay(1500)
                val host = uiState.value.routePlanner.piHost
                val port = uiState.value.routePlanner.piPort
                piCommunicator.pollCommand(host, port) { command ->
                    handlePiCommand(command)
                }
            }
        }
    }

    private fun handlePiCommand(command: JSONObject) {
        val commandId = command.optString("command_id")
        val type = command.optString("type")
        if (commandId.isNotEmpty()) {
            if (!handledPiCommandIds.add(commandId)) return
            if (handledPiCommandIds.size > MAX_HANDLED_COMMANDS) {
                val iterator = handledPiCommandIds.iterator()
                iterator.next()
                iterator.remove()
            }
        }
        when (type) {
            "SET_START" -> {
                val id = command.optString("node_id").ifEmpty { command.optString("label") }
                updateState { copy(routePlanner = routePlanner.copy(selectedStartNodeId = id)) }
            }
            "SET_DESTINATION" -> {
                val id = command.optString("node_id").ifEmpty { command.optString("label") }
                updateState { copy(routePlanner = routePlanner.copy(selectedDestNodeId = id)) }
            }
            "CALCULATE_ROUTE" -> calculateRoute()
            "START_NAVIGATION" -> startNavigation()
            "NAVIGATE" -> navigateFromPi(command)
        }
    }

    private fun navigateFromPi(command: JSONObject) {
        val rawStart = command.optString("start_node_id").ifBlank {
            command.optString("start_label")
        }
        val rawDestination = command.optString("destination_node_id").ifBlank {
            command.optString("destination_label")
        }
        val startId = IndoorMapRepository.resolveLocation(rawStart)
        val destinationId = IndoorMapRepository.resolveLocation(rawDestination)
        if (startId == null || destinationId == null) {
            val missing = buildList {
                if (startId == null) add("start '$rawStart'")
                if (destinationId == null) add("destination '$rawDestination'")
            }.joinToString(" and ")
            sendEventToPi(
                NavigationPayload(
                    type = "ROUTE_ERROR",
                    instruction = "Android could not recognize $missing.",
                ),
            )
            return
        }

        updateState {
            copy(
                selectedTab = 2,
                routePlanner = routePlanner.copy(
                    selectedStartNodeId = startId,
                    selectedDestNodeId = destinationId,
                    calculatedRoute = null,
                    routeId = null,
                    isNavigating = false,
                    isPaused = false,
                ),
            )
        }
        calculateRoute()
        if (uiState.value.routePlanner.calculatedRoute != null) {
            startNavigation()
        }
    }

    private fun updatePiConfig(host: String, port: Int) {
        updateState {
            copy(
                routePlanner = routePlanner.copy(
                    piHost = host,
                    piPort = port,
                ),
            )
        }
    }

    private fun testPiConnection() {
        val host = uiState.value.routePlanner.piHost
        val port = uiState.value.routePlanner.piPort
        piCommunicator.testConnection(host, port)
    }

    private fun sendEventToPi(payload: NavigationPayload) {
        val movement = uiState.value.movementTest
        val event = payload.copy(
            stepCount = payload.stepCount ?: movement.stepCount,
            motionState = payload.motionState ?: movement.motionState,
        )
        val host = uiState.value.routePlanner.piHost
        val port = uiState.value.routePlanner.piPort
        piCommunicator.sendNavigationEvent(host, port, event)
        // Also broadcast to curl /events SSE stream
        httpServer?.broadcastEvent(event)
    }

    private fun sendNavigationSnapshot() {
        val planner = uiState.value.routePlanner
        val route = planner.calculatedRoute ?: return
        val routeId = planner.routeId ?: return
        piCommunicator.sendNavigationSnapshot(
            planner.piHost,
            planner.piPort,
            route,
            routeId,
            planner.currentStepIndex,
            planner.distanceWalkedOnCurrentStep,
            planner.remainingRouteDistanceMeters,
            planner.isNavigating,
            planner.isPaused,
            uiState.value.movementTest.stepCount,
            uiState.value.movementTest.motionState,
        )
    }

    private fun startPhoneSensors(requestPermission: Boolean = false) {
        sensorTracker?.start(windowManager.defaultDisplay.rotation)
        if (
            requestPermission &&
            Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.ACTIVITY_RECOGNITION) != PackageManager.PERMISSION_GRANTED
        ) {
            activityRecognitionPermissionLauncher.launch(Manifest.permission.ACTIVITY_RECOGNITION)
        }
    }

    private fun startHttpServer() {
        val server = AppHttpServer(
            port = 8080,
            onNavigate = { start, destination ->
                val resolvedStart = IndoorMapRepository.resolveLocation(start) ?: start
                val resolvedDest  = IndoorMapRepository.resolveLocation(destination) ?: destination

                // Route calculation is pure (no UI) — safe on background thread
                val route = IndoorMapRepository.calculateShortestPath(resolvedStart, resolvedDest)
                val routeId = route?.let { java.util.UUID.randomUUID().toString() }

                // All UI state mutations and navigation must run on the main thread.
                // Use CountDownLatch so this background thread blocks until main-thread
                // work finishes, then returns the route to AppHttpServer for the HTTP reply.
                val latch = java.util.concurrent.CountDownLatch(1)
                var navigationStarted = false
                runOnUiThread {
                    try {
                        // Update dropdowns with resolved locations
                        updateState {
                            copy(
                                selectedTab = 2,
                                routePlanner = routePlanner.copy(
                                    selectedStartNodeId = resolvedStart,
                                    selectedDestNodeId  = resolvedDest,
                                ),
                            )
                        }
                        if (route != null && routeId != null) {
                            updateState {
                                copy(
                                    routePlanner = routePlanner.copy(
                                        calculatedRoute = route,
                                        routeId = routeId,
                                        isNavigating = false,
                                        isPaused = false,
                                        currentStepIndex = 0,
                                        distanceWalkedOnCurrentStep = 0f,
                                        remainingRouteDistanceMeters = route.totalDistanceMeters,
                                        expectedHeadingDegrees = route.steps.firstOrNull()?.headingDegrees,
                                        offRouteWarning = null,
                                    ),
                                )
                            }
                            piCommunicator.sendRouteReady(
                                uiState.value.routePlanner.piHost,
                                uiState.value.routePlanner.piPort,
                                route,
                                routeId,
                            )
                            // Auto-start navigation immediately
                            beginNavigation()
                            navigationStarted = uiState.value.routePlanner.isNavigating
                        }
                    } finally {
                        latch.countDown()
                    }
                }
                val completed = latch.await(10, java.util.concurrent.TimeUnit.SECONDS)
                NavigationStartResult(
                    route = route,
                    navigationStarted = completed && navigationStarted,
                    routeId = routeId,
                    message = if (completed && navigationStarted) null else "Android could not start navigation",
                )
            },
            onSetStart = { start ->
                val resolved = IndoorMapRepository.resolveLocation(start) ?: start
                val exists = IndoorMapRepository.nodes.any { it.id == resolved }
                if (exists) {
                    val latch = java.util.concurrent.CountDownLatch(1)
                    runOnUiThread {
                        updateState { copy(routePlanner = routePlanner.copy(selectedStartNodeId = resolved)) }
                        latch.countDown()
                    }
                    latch.await(5, java.util.concurrent.TimeUnit.SECONDS)
                    true
                } else false
            },
            onSetDestination = { destination ->
                val resolved = IndoorMapRepository.resolveLocation(destination) ?: destination
                val exists = IndoorMapRepository.nodes.any { it.id == resolved }
                if (exists) {
                    val latch = java.util.concurrent.CountDownLatch(1)
                    runOnUiThread {
                        updateState { copy(routePlanner = routePlanner.copy(selectedDestNodeId = resolved)) }
                        latch.countDown()
                    }
                    latch.await(5, java.util.concurrent.TimeUnit.SECONDS)
                    true
                } else false
            },
            onCalculateRoute = {
                val latch = java.util.concurrent.CountDownLatch(1)
                runOnUiThread { calculateRoute(); latch.countDown() }
                latch.await(10, java.util.concurrent.TimeUnit.SECONDS)
                uiState.value.routePlanner.calculatedRoute
            },
            onStartNavigation = {
                val latch = java.util.concurrent.CountDownLatch(1)
                runOnUiThread { startNavigation(); latch.countDown() }
                latch.await(5, java.util.concurrent.TimeUnit.SECONDS)
                uiState.value.routePlanner.isNavigating
            },
            onPauseNavigation = {
                val latch = java.util.concurrent.CountDownLatch(1)
                runOnUiThread { pauseNavigation(); latch.countDown() }
                latch.await(5, java.util.concurrent.TimeUnit.SECONDS)
            },
            onResumeNavigation = {
                val latch = java.util.concurrent.CountDownLatch(1)
                runOnUiThread { resumeNavigation(); latch.countDown() }
                latch.await(5, java.util.concurrent.TimeUnit.SECONDS)
            },
            onCancelNavigation = {
                val latch = java.util.concurrent.CountDownLatch(1)
                runOnUiThread { cancelNavigation(); latch.countDown() }
                latch.await(5, java.util.concurrent.TimeUnit.SECONDS)
            },
            onGetStatus = {
                // Read-only snapshot — safe from any thread via volatile snapshot read
                val planner = uiState.value.routePlanner
                val route = planner.calculatedRoute
                val currentStep = route?.steps?.getOrNull(planner.currentStepIndex)
                JSONObject().apply {
                    put("is_navigating", planner.isNavigating)
                    put("is_paused", planner.isPaused)
                    put("start", planner.selectedStartNodeId)
                    put("destination", planner.selectedDestNodeId)
                    put("current_step_index", planner.currentStepIndex)
                    put("total_steps", route?.steps?.size ?: 0)
                    put("remaining_distance_meters", planner.remainingRouteDistanceMeters.toDouble())
                    put("current_instruction", currentStep?.instruction ?: "")
                    put("current_location", currentStep?.targetNodeName ?: planner.selectedStartNodeId)
                    put("next_location", route?.steps?.getOrNull(planner.currentStepIndex + 1)?.targetNodeName ?: planner.selectedDestNodeId)
                    put("heading_degrees", uiState.value.headingDegrees?.toDouble() ?: JSONObject.NULL)
                    put("pi_connected", planner.piConnectionStatus == "Connected")
                    put("phone_ip", planner.phoneIpAddress)
                    put("phone_port", planner.phoneServerPort)
                }
            },
            onLogMessage = { message ->
                runOnUiThread {
                    updateState {
                        copy(
                            routePlanner = routePlanner.copy(
                                lastPiResponse = message,
                            ),
                        )
                    }
                }
            },
        )
        httpServer = server
        server.start()
    }

    private fun onLocalSpeakInstruction(text: String) {
        // Log instruction locally; primary TTS is handled by Pi
        if (ttsReady) {
            // Optional local feedback when debugging
            tts?.speak(text, TextToSpeech.QUEUE_FLUSH, null, "local-nav")
        }
    }

    private fun checkArSupport() {
        updateState { copy(status = "Checking ARCore support", arTrackingState = "Checking", message = null) }
        try {
            ArCoreApk.getInstance().checkAvailabilityAsync(this) { availability ->
                if (isFinishing || isDestroyed) return@checkAvailabilityAsync
                val supported = availability.isSupported
                isArSupported = supported
                if (supported) {
                    createArSession()
                } else {
                    startSensorOnlyMode("This phone is not ARCore-certified.")
                }
            }
        } catch (error: RuntimeException) {
            startSensorOnlyMode("Could not check ARCore support: ${error.message ?: error.javaClass.simpleName}")
        }
    }

    private fun createArSession() {
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            startSensorOnlyMode("Camera permission denied. Running in sensor-only mode.")
            return
        }

        try {
            when (ArCoreApk.getInstance().requestInstall(this, userRequestedArInstall)) {
                ArCoreApk.InstallStatus.INSTALL_REQUESTED -> {
                    userRequestedArInstall = false
                    arInstallPromptShown = true
                    updateState {
                        copy(status = "Waiting for Google Play Services for AR", arTrackingState = "Installing", message = null)
                    }
                    return
                }

                ArCoreApk.InstallStatus.INSTALLED -> Unit
            }

            val session = Session(this)
            session.configure(Config(session))
            session.resume()
            arSession = session
            startSensorsAndCamera(session)
        } catch (error: UnavailableException) {
            handleArFailure(arFailureMessage(error))
        } catch (error: SecurityException) {
            handleArFailure("Camera access was denied while starting ARCore.")
        } catch (error: RuntimeException) {
            handleArFailure("Could not start ARCore: ${error.message ?: error.javaClass.simpleName}")
        }
    }

    private fun startSensorsAndCamera(session: Session) {
        try {
            val view = GLSurfaceView(this).apply {
                setEGLContextClientVersion(2)
                preserveEGLContextOnPause = true
                setRenderer(
                    ArCameraRenderer(
                        session = session,
                        onFrame = { trackingState, x, y, z ->
                            runOnUiThread {
                                if (arSession === session && uiState.value.isTracking) {
                                    updateState {
                                        copy(
                                            arTrackingState = trackingState,
                                            poseX = x,
                                            poseY = y,
                                            poseZ = z,
                                        )
                                    }
                                }
                            }
                        },
                        onError = { message -> runOnUiThread { handleArFailure(message) } },
                    ),
                )
                renderMode = GLSurfaceView.RENDERMODE_CONTINUOUSLY
            }
            cameraView = view
            if (activityResumed) view.onResume()
            startPhoneSensors()
            updateState {
                copy(
                    status = "Tracking active",
                    arTrackingState = "Initializing",
                    isTracking = true,
                    poseX = null,
                    poseY = null,
                    poseZ = null,
                    message = null,
                )
            }
            speakTrackingStarted()
        } catch (error: RuntimeException) {
            handleArFailure("Could not initialize the tracking camera: ${error.message ?: error.javaClass.simpleName}")
        }
    }

    private fun resumeTracking(session: Session) {
        try {
            session.resume()
            cameraView?.onResume()
            startPhoneSensors()
            updateState { copy(status = "Tracking active", isTracking = true, message = null) }
        } catch (error: SecurityException) {
            handleArFailure("Camera access is no longer available.")
        } catch (error: RuntimeException) {
            handleArFailure("Could not resume AR tracking: ${error.message ?: error.javaClass.simpleName}")
        }
    }

    private fun startSensorOnlyMode(message: String? = null) {
        startPhoneSensors()
        updateState {
            copy(
                status = "Tracking active",
                arTrackingState = "Unsupported — Sensor-only mode",
                isTracking = true,
                poseX = null,
                poseY = null,
                poseZ = null,
                message = message,
            )
        }
        speakTrackingStarted()
    }

    private fun handleArFailure(reason: String) {
        cameraView?.onPause()
        cameraView = null
        runCatching { arSession?.pause() }
        arSession?.close()
        arSession = null
        startSensorOnlyMode("ARCore unavailable: $reason")
    }

    private fun stopTracking() {
        cameraView?.onPause()
        if (!uiState.value.routePlanner.isNavigating) sensorTracker?.stop()
        runCatching { arSession?.pause() }
        arSession?.close()
        arSession = null
        cameraView = null
        val currentArState = uiState.value.arTrackingState
        updateState {
            copy(
                status = "Stopped",
                arTrackingState = if (currentArState.startsWith("Unsupported")) "Unsupported — Sensor-only mode" else "Not tracking",
                headingDegrees = null,
                accelerometer = null,
                gyroscope = null,
                magnetometer = null,
                poseX = null,
                poseY = null,
                poseZ = null,
                isTracking = false,
                message = null,
            )
        }
    }

    private fun speakTrackingStarted() {
        val engine = tts
        if (!ttsReady || engine == null) {
            pendingSpeech = true
            return
        }
        pendingSpeech = false
        val languageResult = engine.setLanguage(Locale.getDefault())
        if (languageResult == TextToSpeech.LANG_MISSING_DATA || languageResult == TextToSpeech.LANG_NOT_SUPPORTED) {
            updateState { copy(message = "Text-to-Speech does not support the current device language.") }
            return
        }
        engine.speak("Phone navigation tracking started.", TextToSpeech.QUEUE_FLUSH, null, "tracking-started")
    }

    private fun updateState(transform: TrackingUiState.() -> TrackingUiState) {
        uiState.value = uiState.value.transform()
    }

    private fun arFailureMessage(error: UnavailableException): String = when (error) {
        is UnavailableDeviceNotCompatibleException -> "This phone does not support ARCore."
        is UnavailableUserDeclinedInstallationException -> "Google Play Services for AR installation was declined."
        is UnavailableArcoreNotInstalledException -> "Google Play Services for AR is not installed."
        is UnavailableApkTooOldException -> "Update Google Play Services for AR and try again."
        is UnavailableSdkTooOldException -> "Update this app to a newer ARCore SDK."
        else -> "ARCore could not start: ${error.message ?: error.javaClass.simpleName}"
    }

    companion object {
        private const val MAX_HANDLED_COMMANDS = 512
    }
}