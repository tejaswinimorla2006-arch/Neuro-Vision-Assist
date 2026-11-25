package com.neurovisionassist.phone

import android.util.Log
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.io.OutputStream
import java.io.PrintWriter
import java.net.Inet4Address
import java.net.NetworkInterface
import java.net.ServerSocket
import java.net.Socket
import java.net.URLDecoder
import java.util.concurrent.CopyOnWriteArrayList
import kotlin.concurrent.thread

data class NavigationStartResult(
    val route: RouteResult?,
    val navigationStarted: Boolean,
    val routeId: String? = null,
    val message: String? = null,
)

/**
 * Embedded HTTP server running on the Android phone.
 *
 * Allows Raspberry Pi (or any device on the network) to:
 *   1. Send voice/text commands using curl:
 *      curl -X POST http://<PHONE_IP>:8080/navigate \
 *           -H "Content-Type: application/json" \
 *           -d '{"start": "Student Lounge", "destination": "LH-206"}'
 *      -> Automatically enters start & destination in the app,
 *         calculates route, and starts navigation.
 *
 *   2. Receive real-time navigation commands via curl:
 *      curl -N http://<PHONE_IP>:8080/events   (Server-Sent Events)
 *      or:
 *      curl http://<PHONE_IP>:8080/status      (Current command & progress)
 */
class AppHttpServer(
    private val port: Int = 8080,
    private val onNavigate: (start: String, destination: String) -> NavigationStartResult,
    private val onSetStart: (start: String) -> Boolean,
    private val onSetDestination: (destination: String) -> Boolean,
    private val onCalculateRoute: () -> RouteResult?,
    private val onStartNavigation: () -> Boolean,
    private val onPauseNavigation: () -> Unit,
    private val onResumeNavigation: () -> Unit,
    private val onCancelNavigation: () -> Unit,
    private val onGetStatus: () -> JSONObject,
    private val onLogMessage: (message: String) -> Unit = {},
) {
    private var serverSocket: ServerSocket? = null
    @Volatile private var running = false
    private val sseClients = CopyOnWriteArrayList<OutputStream>()

    fun start() {
        if (running) return
        running = true
        thread(name = "AppHttpServer-Listener", isDaemon = true) {
            try {
                val server = ServerSocket(port)
                serverSocket = server
                Log.i(TAG, "Phone HTTP Server listening on port $port (IP: ${getLocalIpAddress()})")
                onLogMessage("Phone HTTP server started on port $port")

                while (running) {
                    try {
                        val client = server.accept()
                        thread(name = "AppHttpServer-Worker", isDaemon = true) {
                            handleClient(client)
                        }
                    } catch (e: Exception) {
                        if (!running) break
                        Log.w(TAG, "Error accepting client: ${e.message}")
                    }
                }
            } catch (e: Exception) {
                Log.e(TAG, "Failed to start HTTP server on port $port: ${e.message}", e)
                onLogMessage("Failed to start HTTP server on port $port: ${e.message}")
                running = false
            }
        }
    }

    fun stop() {
        running = false
        sseClients.forEach {
            runCatching { it.close() }
        }
        sseClients.clear()
        runCatching { serverSocket?.close() }
        serverSocket = null
    }

    fun broadcastEvent(payload: NavigationPayload) {
        if (sseClients.isEmpty()) return
        val json = JSONObject().apply {
            put("type", payload.type)
            put("instruction", payload.instruction ?: "")
            put("distance_remaining_meters", payload.distanceRemainingMeters.toDouble())
            put("current_location", payload.currentLocation)
            put("next_location", payload.nextLocation)
            put("heading", payload.heading?.toDouble() ?: JSONObject.NULL)
            put("expected_heading", payload.expectedHeading?.toDouble() ?: JSONObject.NULL)
            put("timestamp", payload.timestamp)
            payload.routeId?.let { put("route_id", it) }
            payload.currentStepIndex?.let { put("current_step_index", it) }
            payload.distanceWalkedOnCurrentStep?.let { put("distance_walked_on_current_step", it.toDouble()) }
            payload.travelledDistanceMeters?.let { put("travelled_distance_meters", it.toDouble()) }
            payload.isNavigating?.let { put("is_navigating", it) }
            payload.isPaused?.let { put("is_paused", it) }
            payload.stepCount?.let { put("step_count", it) }
            payload.motionState?.let { put("motion_state", it) }
        }.toString()

        val sseData = "data: $json\n\n".toByteArray(Charsets.UTF_8)
        val deadClients = mutableListOf<OutputStream>()
        for (client in sseClients) {
            try {
                client.write(sseData)
                client.flush()
            } catch (e: Exception) {
                deadClients.add(client)
            }
        }
        if (deadClients.isNotEmpty()) {
            sseClients.removeAll(deadClients)
        }
    }

    private fun handleClient(socket: Socket) {
        try {
            socket.soTimeout = 15000
            val input = BufferedReader(InputStreamReader(socket.getInputStream(), Charsets.UTF_8))
            val output = socket.getOutputStream()
            val writer = PrintWriter(output, false)

            val requestLine = input.readLine() ?: return
            val parts = requestLine.split(" ")
            if (parts.size < 2) return

            val method = parts[0].uppercase()
            val rawPath = parts[1]
            val path = if (rawPath.contains("?")) rawPath.substringBefore("?") else rawPath
            val queryString = if (rawPath.contains("?")) rawPath.substringAfter("?") else ""

            // Read headers
            var contentLength = 0
            var line: String?
            while (true) {
                line = input.readLine()
                if (line.isNullOrEmpty()) break
                val lower = line.lowercase()
                if (lower.startsWith("content-length:")) {
                    contentLength = line.substring(15).trim().toIntOrNull() ?: 0
                }
            }

            // Read body if any
            val body = if (contentLength > 0) {
                val chars = CharArray(contentLength)
                var readTotal = 0
                while (readTotal < contentLength) {
                    val r = input.read(chars, readTotal, contentLength - readTotal)
                    if (r < 0) break
                    readTotal += r
                }
                String(chars, 0, readTotal)
            } else {
                ""
            }

            // Handle CORS pre-flight
            if (method == "OPTIONS") {
                sendResponse(output, 200, "OK", "application/json", "{\"status\":\"ok\"}")
                socket.close()
                return
            }

            onLogMessage("curl $method $rawPath")

            when {
                // ── POST /navigate: Automatically enter start & destination, calculate route & start navigation
                method == "POST" && (path == "/navigate" || path == "/route") -> {
                    val (start, dest) = parseStartAndDest(body, queryString)
                    if (start.isBlank() || dest.isBlank()) {
                        sendResponse(
                            output, 400, "Bad Request", "application/json",
                            JSONObject().put("status", "error").put(
                                "message",
                                "source and destination are required",
                            ).toString(),
                        )
                        socket.close()
                        return
                    }

                    val result = onNavigate(start, dest)
                    val route = result.route
                    if (route == null) {
                        sendResponse(
                            output, 400, "Bad Request", "application/json",
                            JSONObject().put("status", "error")
                                .put("message", "Could not calculate route between '$start' and '$dest'").toString(),
                        )
                    } else if (!result.navigationStarted) {
                        sendResponse(
                            output, 409, "Conflict", "application/json",
                            JSONObject().put("status", "error")
                                .put("navigation_started", false)
                                .put("message", result.message ?: "Navigation did not start").toString(),
                        )
                    } else {
                        val responseJson = JSONObject().apply {
                            put("status", "success")
                            put("navigation_started", true)
                            put("route_id", result.routeId ?: "")
                            put("start", route.startNode.name)
                            put("destination", route.destinationNode.name)
                            put("total_distance_meters", route.totalDistanceMeters.toDouble())
                            put("current_step", 1)
                            put("total_steps", route.steps.size)
                            put("first_instruction", route.steps.firstOrNull()?.instruction ?: "")
                            put("current_instruction", route.steps.firstOrNull()?.instruction ?: "")
                            put("steps", JSONArray().apply {
                                route.steps.forEachIndexed { idx, s ->
                                    put(JSONObject().apply {
                                        put("step", idx + 1)
                                        put("instruction", s.instruction)
                                        put("distance_meters", s.distanceMeters.toDouble())
                                        put("heading_degrees", s.headingDegrees.toDouble())
                                        put("target", s.targetNodeName)
                                    })
                                }
                            })
                        }
                        sendResponse(output, 200, "OK", "application/json", responseJson.toString())
                    }
                    socket.close()
                }

                // ── GET /events: Server-Sent Events stream for real-time curl output
                method == "GET" && path == "/events" -> {
                    // Send SSE headers
                    writer.print("HTTP/1.1 200 OK\r\n")
                    writer.print("Content-Type: text/event-stream; charset=UTF-8\r\n")
                    writer.print("Cache-Control: no-cache\r\n")
                    writer.print("Connection: keep-alive\r\n")
                    writer.print("Access-Control-Allow-Origin: *\r\n")
                    writer.print("\r\n")
                    writer.flush()

                    val connectJson = JSONObject().apply {
                        put("type", "STREAM_CONNECTED")
                        put("message", "Live navigation stream connected")
                        put("status", onGetStatus())
                    }.toString()
                    output.write("data: $connectJson\n\n".toByteArray(Charsets.UTF_8))
                    output.flush()

                    sseClients.add(output)
                    // Keep socket open; do not close here.
                    // When client disconnects (e.g. Ctrl+C on curl), writing in broadcastEvent will fail and clean up.
                }

                // ── GET /status or GET /command: Real-time navigation state snapshot
                method == "GET" && (path == "/status" || path == "/command" || path == "/nav") -> {
                    val status = onGetStatus()
                    sendResponse(output, 200, "OK", "application/json", status.toString())
                    socket.close()
                }

                // ── POST /set_start
                method == "POST" && path == "/set_start" -> {
                    val location = parseSingleParam(body, queryString, "location", "start")
                    val ok = onSetStart(location)
                    val resp = JSONObject().put("status", if (ok) "success" else "error").put("start", location).toString()
                    sendResponse(output, if (ok) 200 else 400, if (ok) "OK" else "Bad Request", "application/json", resp)
                    socket.close()
                }

                // ── POST /set_destination
                method == "POST" && path == "/set_destination" -> {
                    val location = parseSingleParam(body, queryString, "location", "destination", "dest")
                    val ok = onSetDestination(location)
                    val resp = JSONObject().put("status", if (ok) "success" else "error").put("destination", location).toString()
                    sendResponse(output, if (ok) 200 else 400, if (ok) "OK" else "Bad Request", "application/json", resp)
                    socket.close()
                }

                // ── POST /calculate_route
                method == "POST" && path == "/calculate_route" -> {
                    val route = onCalculateRoute()
                    if (route == null) {
                        sendResponse(output, 400, "Bad Request", "application/json", "{\"status\":\"error\",\"message\":\"Could not calculate route\"}")
                    } else {
                        val resp = JSONObject().put("status", "success").put("total_distance_meters", route.totalDistanceMeters.toDouble())
                        sendResponse(output, 200, "OK", "application/json", resp.toString())
                    }
                    socket.close()
                }

                // ── POST /start_navigation
                method == "POST" && path == "/start_navigation" -> {
                    val ok = onStartNavigation()
                    sendResponse(output, 200, "OK", "application/json", "{\"status\":\"${if (ok) "started" else "failed"}\"}")
                    socket.close()
                }

                // ── POST /pause_navigation
                method == "POST" && path == "/pause_navigation" -> {
                    onPauseNavigation()
                    sendResponse(output, 200, "OK", "application/json", "{\"status\":\"paused\"}")
                    socket.close()
                }

                // ── POST /resume_navigation
                method == "POST" && path == "/resume_navigation" -> {
                    onResumeNavigation()
                    sendResponse(output, 200, "OK", "application/json", "{\"status\":\"resumed\"}")
                    socket.close()
                }

                // ── POST /cancel_navigation
                method == "POST" && path == "/cancel_navigation" -> {
                    onCancelNavigation()
                    sendResponse(output, 200, "OK", "application/json", "{\"status\":\"cancelled\"}")
                    socket.close()
                }

                // ── GET /ping
                method == "GET" && path == "/ping" -> {
                    val pingJson = JSONObject().apply {
                        put("status", "ok")
                        put("service", "Neuro Vision Assist Phone Server")
                        put("port", port)
                        put("ip", getLocalIpAddress())
                    }.toString()
                    sendResponse(output, 200, "OK", "application/json", pingJson)
                    socket.close()
                }

                // ── Root / Help endpoint
                else -> {
                    val helpJson = JSONObject().apply {
                        put("service", "Neuro Vision Assist Phone Server")
                        put("ip", getLocalIpAddress())
                        put("port", port)
                        put("curl_examples", JSONObject().apply {
                            put(
                                "start_navigation",
                                "curl -X POST http://${getLocalIpAddress()}:$port/navigate -H \"Content-Type: application/json\" -d '{\"start\": \"Student Lounge\", \"destination\": \"LH-206\"}'"
                            )
                            put(
                                "stream_commands",
                                "curl -N http://${getLocalIpAddress()}:$port/events"
                            )
                            put(
                                "get_status",
                                "curl http://${getLocalIpAddress()}:$port/status"
                            )
                        })
                    }.toString(2)
                    sendResponse(output, 200, "OK", "application/json", helpJson)
                    socket.close()
                }
            }
        } catch (e: Exception) {
            Log.w(TAG, "Client handle error: ${e.message}")
            runCatching { socket.close() }
        }
    }

    private fun sendResponse(
        output: OutputStream,
        statusCode: Int,
        statusText: String,
        contentType: String,
        body: String,
    ) {
        val bytes = body.toByteArray(Charsets.UTF_8)
        val headers = buildString {
            append("HTTP/1.1 $statusCode $statusText\r\n")
            append("Content-Type: $contentType; charset=UTF-8\r\n")
            append("Content-Length: ${bytes.size}\r\n")
            append("Connection: close\r\n")
            append("Access-Control-Allow-Origin: *\r\n")
            append("Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n")
            append("Access-Control-Allow-Headers: Content-Type, Accept\r\n")
            append("\r\n")
        }.toByteArray(Charsets.UTF_8)
        output.write(headers)
        output.write(bytes)
        output.flush()
    }

    private fun parseStartAndDest(body: String, queryString: String): Pair<String, String> {
        var start = ""
        var dest = ""

        // Try JSON body
        if (body.isNotBlank() && body.trim().startsWith("{")) {
            runCatching {
                val json = JSONObject(body)
                start = json.optString(
                    "start",
                    json.optString("source", json.optString("start_location", "")),
                )
                dest = json.optString("destination", json.optString("dest", json.optString("target", "")))
            }
        }

        // Try query string fallback
        if (dest.isBlank() && queryString.isNotBlank()) {
            val params = parseQuery(queryString)
            if (start.isBlank()) start = params["start"] ?: params["source"] ?: params["start_location"] ?: ""
            dest = params["destination"] ?: params["dest"] ?: params["target"] ?: ""
        }

        // Try urlencoded body fallback
        if (dest.isBlank() && body.isNotBlank() && body.contains("=")) {
            val params = parseQuery(body)
            if (start.isBlank()) start = params["start"] ?: params["source"] ?: params["start_location"] ?: ""
            dest = params["destination"] ?: params["dest"] ?: params["target"] ?: ""
        }

        return Pair(start.trim(), dest.trim())
    }

    private fun parseSingleParam(body: String, queryString: String, vararg paramNames: String): String {
        if (body.isNotBlank() && body.trim().startsWith("{")) {
            runCatching {
                val json = JSONObject(body)
                for (name in paramNames) {
                    val v = json.optString(name, "")
                    if (v.isNotBlank()) return v.trim()
                }
            }
        }
        val queryParams = parseQuery(if (body.contains("=")) body else queryString)
        for (name in paramNames) {
            val v = queryParams[name]
            if (!v.isNullOrBlank()) return v.trim()
        }
        return ""
    }

    private fun parseQuery(query: String): Map<String, String> {
        val result = mutableMapOf<String, String>()
        for (part in query.split("&")) {
            val kv = part.split("=", limit = 2)
            if (kv.isNotEmpty()) {
                val key = URLDecoder.decode(kv[0], "UTF-8")
                val value = if (kv.size > 1) URLDecoder.decode(kv[1], "UTF-8") else ""
                result[key] = value
            }
        }
        return result
    }

    companion object {
        private const val TAG = "AppHttpServer"

        fun getLocalIpAddress(): String {
            try {
                val interfaces = NetworkInterface.getNetworkInterfaces() ?: return "127.0.0.1"
                for (intf in interfaces) {
                    val addrs = intf.inetAddresses ?: continue
                    for (addr in addrs) {
                        if (!addr.isLoopbackAddress && addr is Inet4Address) {
                            val host = addr.hostAddress
                            if (!host.isNullOrEmpty() && host != "127.0.0.1") {
                                return host
                            }
                        }
                    }
                }
            } catch (e: Exception) {
                Log.w(TAG, "Error getting local IP: ${e.message}")
            }
            return "127.0.0.1"
        }
    }
}
