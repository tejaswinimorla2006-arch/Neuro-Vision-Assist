package com.neurovisionassist.phone

import android.util.Log
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.util.UUID
import java.util.concurrent.atomic.AtomicBoolean

data class NavigationPayload(
    val type: String,
    val instruction: String? = null,
    val distanceRemainingMeters: Float = 0f,
    val currentLocation: String = "",
    val nextLocation: String = "",
    val heading: Float? = null,
    val expectedHeading: Float? = null,
    val timestamp: Long = System.currentTimeMillis(),
    val routeId: String? = null,
    val currentStepIndex: Int? = null,
    val distanceWalkedOnCurrentStep: Float? = null,
    val travelledDistanceMeters: Float? = null,
    val isNavigating: Boolean? = null,
    val isPaused: Boolean? = null,
    val stepCount: Int? = null,
    val motionState: String? = null,
)

class PiCommunicator(
    private val scope: CoroutineScope,
    private val onConnectionStatusUpdate: (isConnected: Boolean, statusText: String, lastSent: String, lastResponse: String) -> Unit,
    private val onTransportRestored: () -> Unit,
) {
    private data class PendingEvent(
        val id: String,
        val host: String,
        val port: Int,
        val json: String,
    )

    private val lock = Any()
    private val pendingEvents = LinkedHashMap<String, PendingEvent>()
    private val polling = AtomicBoolean(false)
    private var sendingEvents = false
    @Volatile private var connected = false

    fun pollCommand(
        host: String,
        port: Int,
        onCommand: (JSONObject) -> Unit,
    ) {
        if (!polling.compareAndSet(false, true)) return
        scope.launch(Dispatchers.IO) {
            val url = "http://$host:$port/cmd"
            try {
                val (statusCode, body) = request("GET", url)
                if (statusCode !in 200..299) {
                    setConnectionStatus(false, "Disconnected", "GET $url", "HTTP $statusCode: $body")
                    return@launch
                }

                val wasConnected = connected
                setConnectionStatus(true, "Connected", "GET $url", "HTTP $statusCode")
                if (!wasConnected) withContext(Dispatchers.Main) { onTransportRestored() }

                val command = JSONObject(body)
                val type = command.optString("type", "NONE")
                if (type != "NONE") {
                    val commandId = command.optString("command_id")
                    withContext(Dispatchers.Main) {
                        onCommand(command)
                    }
                    if (commandId.isNotEmpty()) {
                        acknowledgeCommand(host, port, commandId)
                    }
                }
            } catch (error: Exception) {
                Log.w(TAG, "Pi command poll failed: ${error.message}", error)
                setConnectionStatus(false, "Disconnected", "GET $url", error.message ?: error.javaClass.simpleName)
            } finally {
                polling.set(false)
            }
        }
    }

    fun testConnection(host: String, port: Int) {
        scope.launch(Dispatchers.IO) {
            val url = "http://$host:$port/ping"
            val (success, responseText) = try {
                val (statusCode, body) = request("GET", url)
                Pair(statusCode in 200..299, "HTTP $statusCode: $body")
            } catch (error: Exception) {
                Pair(false, error.message ?: error.javaClass.simpleName)
            }
            setConnectionStatus(
                success,
                if (success) "Connected" else "Disconnected",
                "GET $url",
                responseText,
            )
        }
    }

    fun sendNavigationEvent(host: String, port: Int, payload: NavigationPayload) {
        enqueue(host, port, payloadJson(payload))
    }

    fun sendRouteReady(host: String, port: Int, route: RouteResult, routeId: String) {
        enqueue(
            host,
            port,
            JSONObject()
                .put("type", "ROUTE_READY")
                .put("route_id", routeId)
                .put("start", route.startNode.name)
                .put("destination", route.destinationNode.name)
                .put("total_distance", route.totalDistanceMeters.toDouble())
                .put("distance_remaining", route.totalDistanceMeters.toDouble())
                .put("route", routeJson(route)),
        )
    }

    fun sendNavigationSnapshot(
        host: String,
        port: Int,
        route: RouteResult,
        routeId: String,
        currentStepIndex: Int,
        distanceWalkedOnCurrentStep: Float,
        distanceRemaining: Float,
        isNavigating: Boolean,
        isPaused: Boolean,
        stepCount: Int,
        motionState: String,
    ) {
        val currentStep = route.steps.getOrNull(currentStepIndex)
        val nextStep = route.steps.getOrNull(currentStepIndex + 1)
        enqueue(
            host,
            port,
            JSONObject()
                .put("type", "NAVIGATION_STATE_SYNC")
                .put("route_id", routeId)
                .put("route", routeJson(route))
                .put("current_step_index", currentStepIndex)
                .put("distance_walked_on_current_step", distanceWalkedOnCurrentStep.toDouble())
                .put("distance_remaining", distanceRemaining.toDouble())
                .put("current_location", currentStep?.targetNodeName ?: route.startNode.name)
                .put("next_location", nextStep?.targetNodeName ?: route.destinationNode.name)
                .put("is_navigating", isNavigating)
                .put("is_paused", isPaused)
                .put("step_count", stepCount)
                .put("motion_state", motionState),
        )
    }

    fun close() {
        synchronized(lock) {
            pendingEvents.clear()
        }
    }

    private fun enqueue(host: String, port: Int, payload: JSONObject) {
        val eventId = UUID.randomUUID().toString()
        payload.put("event_id", eventId)
        synchronized(lock) {
            pendingEvents[eventId] = PendingEvent(eventId, host, port, payload.toString())
        }
        Log.d(TAG, "Queued Pi HTTP event $eventId: ${payload.optString("type")}")
        sendPendingEvents()
    }

    private fun sendPendingEvents() {
        synchronized(lock) {
            if (sendingEvents) return
            sendingEvents = true
        }
        scope.launch(Dispatchers.IO) {
            try {
                var retryDelayMs = 1000L
                while (true) {
                    val event = synchronized(lock) { pendingEvents.values.firstOrNull() }
                    if (event == null) break

                    val url = "http://${event.host}:${event.port}/nav"
                    try {
                        val (statusCode, body) = request("POST", url, event.json)
                        val accepted = statusCode in 200..299 &&
                            JSONObject(body).optBoolean("accepted", false)
                        if (!accepted) {
                            setConnectionStatus(false, "Reconnecting", event.json, "HTTP $statusCode: $body")
                            delay(retryDelayMs)
                            retryDelayMs = (retryDelayMs * 2).coerceAtMost(30_000L)
                            continue
                        }

                        synchronized(lock) { pendingEvents.remove(event.id) }
                        retryDelayMs = 1000L
                        setConnectionStatus(true, "Connected", event.json, "HTTP $statusCode: $body")
                    } catch (error: Exception) {
                        Log.w(TAG, "Pi event delivery failed; it will be retried: ${error.message}", error)
                        setConnectionStatus(false, "Reconnecting", event.json, error.message ?: error.javaClass.simpleName)
                        delay(retryDelayMs)
                        retryDelayMs = (retryDelayMs * 2).coerceAtMost(30_000L)
                    }
                }
            } finally {
                synchronized(lock) { sendingEvents = false }
                if (synchronized(lock) { pendingEvents.isNotEmpty() }) sendPendingEvents()
            }
        }
    }

    private suspend fun acknowledgeCommand(host: String, port: Int, commandId: String) {
        val url = "http://$host:$port/cmd/ack"
        val body = JSONObject().put("command_id", commandId).toString()
        try {
            val (statusCode, response) = request("POST", url, body)
            if (statusCode !in 200..299 || !JSONObject(response).optBoolean("accepted", false)) {
                Log.w(TAG, "Pi command acknowledgement rejected: HTTP $statusCode: $response")
            }
        } catch (error: Exception) {
            Log.w(TAG, "Pi command acknowledgement failed: ${error.message}", error)
        }
    }

    private fun request(method: String, urlString: String, body: String? = null): Pair<Int, String> {
        var connection: HttpURLConnection? = null
        try {
            connection = (URL(urlString).openConnection() as HttpURLConnection).apply {
                requestMethod = method
                setRequestProperty("Accept", "application/json")
                connectTimeout = 5000
                readTimeout = 8000
                if (body != null) {
                    setRequestProperty("Content-Type", "application/json; charset=UTF-8")
                    doOutput = true
                }
            }
            if (body != null) {
                connection.outputStream.bufferedWriter(Charsets.UTF_8).use { it.write(body) }
            }
            val statusCode = connection.responseCode
            val stream = if (statusCode in 200..299) connection.inputStream else connection.errorStream
            val response = stream?.bufferedReader()?.use { it.readText() } ?: ""
            return statusCode to response
        } finally {
            connection?.disconnect()
        }
    }

    private fun payloadJson(payload: NavigationPayload): JSONObject = JSONObject().apply {
        put("type", payload.type)
        put("instruction", payload.instruction ?: "")
        put("distance_remaining", payload.distanceRemainingMeters.toDouble())
        put("current_location", payload.currentLocation)
        put("next_location", payload.nextLocation)
        put("heading", payload.heading?.toDouble() ?: JSONObject.NULL)
        put("expected_heading", payload.expectedHeading?.toDouble() ?: JSONObject.NULL)
        put("timestamp", payload.timestamp)
        payload.routeId?.let { put("route_id", it) }
        payload.currentStepIndex?.let { put("current_step_index", it) }
        payload.distanceWalkedOnCurrentStep?.let { put("distance_walked_on_current_step", it.toDouble()) }
        payload.travelledDistanceMeters?.let { put("travelled_distance", it.toDouble()) }
        payload.isNavigating?.let { put("is_navigating", it) }
        payload.isPaused?.let { put("is_paused", it) }
        payload.stepCount?.let { put("step_count", it) }
        payload.motionState?.let { put("motion_state", it) }
    }

    private fun routeJson(route: RouteResult): JSONObject {
        val pathNodes = JSONArray().apply {
            route.pathNodes.forEach { node ->
                put(JSONObject().put("id", node.id).put("name", node.name))
            }
        }
        val steps = JSONArray().apply {
            route.steps.forEachIndexed { index, step ->
                val previousHeading = route.steps.getOrNull(index - 1)?.headingDegrees
                val turnDirection = if (step.distanceMeters <= 0f) {
                    "arrival"
                } else if (previousHeading == null) {
                    "start"
                } else {
                    turnDirection(previousHeading, step.headingDegrees)
                }
                val target = route.pathNodes.getOrNull(index + 1) ?: route.destinationNode
                put(
                    JSONObject()
                        .put("instruction", step.instruction)
                        .put("distance_meters", step.distanceMeters.toDouble())
                        .put("heading_degrees", step.headingDegrees.toDouble())
                        .put("turn_direction", turnDirection)
                        .put("target_node_id", target.id)
                        .put("target_node", step.targetNodeName),
                )
            }
        }
        return JSONObject()
            .put("start", JSONObject().put("id", route.startNode.id).put("name", route.startNode.name))
            .put("destination", JSONObject().put("id", route.destinationNode.id).put("name", route.destinationNode.name))
            .put("path_nodes", pathNodes)
            .put("steps", steps)
            .put("total_distance_meters", route.totalDistanceMeters.toDouble())
    }

    private fun turnDirection(previousHeading: Float, currentHeading: Float): String {
        val delta = (currentHeading - previousHeading + 540f) % 360f - 180f
        return when {
            kotlin.math.abs(delta) > 150f -> "around"
            delta > 30f -> "right"
            delta < -30f -> "left"
            else -> "straight"
        }
    }

    private fun setConnectionStatus(connectedNow: Boolean, status: String, sent: String, response: String) {
        connected = connectedNow
        scope.launch(Dispatchers.Main) {
            onConnectionStatusUpdate(connectedNow, status, sent, response)
        }
    }

    companion object {
        private const val TAG = "PiCommunicator"
    }
}
