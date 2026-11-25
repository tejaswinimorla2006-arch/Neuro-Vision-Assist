package com.neurovisionassist.phone

import java.util.PriorityQueue

data class MapNode(
    val id: String,
    val name: String,
    val isRoom: Boolean = true,
)

data class MapEdge(
    val fromId: String,
    val toId: String,
    val distanceMeters: Float,
    val headingDegrees: Float,
    val description: String = "",
)

data class RouteStep(
    val instruction: String,
    val distanceMeters: Float,
    val headingDegrees: Float,
    val targetNodeName: String,
)

data class RouteResult(
    val startNode: MapNode,
    val destinationNode: MapNode,
    val totalDistanceMeters: Float,
    val pathNodes: List<MapNode>,
    val steps: List<RouteStep>,
)

// ── ISE 2nd Floor — distances from map image (ft × 0.3048 = m) ───────────────
//
// Map layout (North = top):
//
//  NORTH CORRIDOR (east–west):
//    [LH-207][LH-206][Washroom]─[jn_top_w]─15m─[jn_top_mid]─18.5m─[jn_top_stair]
//                                                LH-205/StaffRoom    Lift(7.5m)/Stairs(7m)
//
//  WEST VERTICAL CORRIDOR (north–south from jn_top_w):
//    [jn_top_w]─2m─[jn_l208]─8.84m─[jn_l209]─8.84m─[jn_l210]─4.4m─[jn_lift_w]
//               L-208(W)/L-213(E)  L-209(W)/L-212(E)  L-210(W)/L-211(E)
//
//  SOUTH CORRIDOR (east–west, LH row):
//    [jn_l208]─9m─[jn_lh204]─7.92m─[jn_lh203]─7.92m─[jn_lh202]─10.06m─[jn_lh201]─7.92m─[jn_lounge]
//              LH-204(5.49m)  LH-203(5.03m)    LH-202(3.96m)     LH-201(5.03m)   Library/Lounge
//    jn_lounge ─10.67m north─ jn_top_stair
//
//  CROSS-CORRIDORS (north–south):
//    jn_lh203 ↔ jn_top_mid   10.06 m
//    jn_lh202 ↔ jn_top_mid    7.92 m
//    jn_lh201 ↔ jn_top_stair 10.06 m

private const val FT = 0.3048f

object IndoorMapRepository {

    val nodes: List<MapNode> = listOf(
        // Rooms / labs (user-selectable)
        MapNode("LH-201",         "LH-201"),
        MapNode("LH-202",         "LH-202"),
        MapNode("LH-203",         "LH-203"),
        MapNode("LH-204",         "LH-204"),
        MapNode("LH-205",         "LH-205"),
        MapNode("LH-206",         "LH-206"),
        MapNode("LH-207",         "LH-207"),
        MapNode("L-208",          "L-208"),
        MapNode("L-209",          "L-209"),
        MapNode("L-210",          "L-210"),
        MapNode("L-211",          "L-211"),
        MapNode("L-212",          "L-212"),
        MapNode("L-213",          "L-213"),
        MapNode("Staff Room",     "Staff Room"),
        MapNode("Staff WC",       "Staff WC"),
        MapNode("Washroom",       "Washroom"),
        MapNode("Library",        "Library"),
        MapNode("Student Lounge", "Student Lounge"),
        MapNode("Lift",           "Lift"),
        MapNode("Stairs (West)",  "Stairs (West)"),
        MapNode("Stairs (East)",  "Stairs (East)"),
        MapNode("Balcony",        "Balcony"),
        // Corridor junctions (internal, not selectable)
        MapNode("jn_top_w",     "North-West Junction",        isRoom = false),
        MapNode("jn_top_mid",   "North Corridor Mid Junction", isRoom = false),
        MapNode("jn_top_stair", "North-East Junction",        isRoom = false),
        MapNode("jn_lh204",     "Junction at LH-204",         isRoom = false),
        MapNode("jn_lh203",     "Junction at LH-203",         isRoom = false),
        MapNode("jn_lh202",     "Junction at LH-202",         isRoom = false),
        MapNode("jn_lh201",     "Junction at LH-201",         isRoom = false),
        MapNode("jn_lounge",    "Junction at Lounge",         isRoom = false),
        MapNode("jn_l208",      "Junction at L-208/L-213",    isRoom = false),
        MapNode("jn_l209",      "Junction at L-209/L-212",    isRoom = false),
        MapNode("jn_l210",      "Junction at L-210/L-211",    isRoom = false),
        MapNode("jn_lift_w",    "West Stair/Lift Junction",   isRoom = false),
    )

    private val nodesById = nodes.associateBy { it.id }

    val userLocations: List<MapNode> = nodes.filter { it.isRoom }.sortedBy { it.name }

    fun resolveLocation(input: String?): String? {
        if (input.isNullOrBlank()) return null
        val trimmed = input.trim()

        // 1. Exact ID match
        if (nodesById.containsKey(trimmed)) return trimmed

        // 2. Case-insensitive exact match
        val lower = trimmed.lowercase()
        nodes.firstOrNull { it.id.lowercase() == lower || it.name.lowercase() == lower }?.let { return it.id }

        // 3. Strip voice and navigation prefixes
        val cleaned = lower
            .replace(Regex("^(i am at|i'm at|i want to go to|take me to|navigate to|go to|guide me to|directions to|route to|start from|from|to|at|in|near)\\s+"), "")
            .trim()

        nodes.firstOrNull { it.id.lowercase() == cleaned || it.name.lowercase() == cleaned }?.let { return it.id }

        // 4. Aliases
        val aliasMap = mapOf(
            "lounge" to "Student Lounge",
            "student lounge" to "Student Lounge",
            "students lounge" to "Student Lounge",
            "student's lounge" to "Student Lounge",
            "library" to "Library",
            "dept library" to "Library",
            "department library" to "Library",
            "washroom" to "Washroom",
            "toilet" to "Washroom",
            "restroom" to "Washroom",
            "staff room" to "Staff Room",
            "staff" to "Staff Room",
            "staff wc" to "Staff WC",
            "staff washroom" to "Staff WC",
            "staff toilet" to "Staff WC",
            "lift" to "Lift",
            "elevator" to "Lift",
            "stairs" to "Stairs (West)",
            "staircase" to "Stairs (West)",
            "stairs west" to "Stairs (West)",
            "stairs (west)" to "Stairs (West)",
            "stairs east" to "Stairs (East)",
            "stairs (east)" to "Stairs (East)",
            "balcony" to "Balcony",
            // Pi node identifiers
            "lh201" to "LH-201", "lh202" to "LH-202", "lh203" to "LH-203", "lh204" to "LH-204",
            "lh205" to "LH-205", "lh206" to "LH-206", "lh207" to "LH-207",
            "l208" to "L-208", "l209" to "L-209", "l210" to "L-210",
            "l211" to "L-211", "l212" to "L-212", "l213" to "L-213",
            "stairs_west" to "Stairs (West)", "stairs_east" to "Stairs (East)",
        )
        aliasMap[cleaned]?.let { return it }

        // 5. Room / Lab numbers e.g. "206", "lh 206", "lh-206", "room 206", "lab 208", "l208"
        val numberRegex = Regex("(?:lh|l|room|lab)?\\s*[-_]?\\s*(20[1-7]|2[0-1][0-3])")
        val match = numberRegex.find(cleaned)
        if (match != null) {
            val num = match.groupValues[1].toIntOrNull()
            if (num != null) {
                if (num in 201..207) return "LH-$num"
                if (num in 208..213) return "L-$num"
            }
        }

        // 6. Substring match across user locations
        for (node in userLocations) {
            val nodeClean = node.name.lowercase().replace("-", "").replace(" ", "")
            val qClean = cleaned.replace("-", "").replace(" ", "")
            if (nodeClean.contains(qClean) || (qClean.length >= 3 && qClean.contains(nodeClean))) {
                return node.id
            }
        }

        return null
    }

    val edges: List<MapEdge> = buildList {
        fun bi(from: String, to: String, dist: Float, heading: Float, desc: String = "") {
            add(MapEdge(from, to, dist, heading, desc))
            add(MapEdge(to, from, dist, (heading + 180f) % 360f, desc))
        }

        // ── North corridor (east–west) ────────────────────────────────────────
        // LH-207: 34ft deep → stub = 34ft/2 = 5.18 m
        bi("LH-207",        "jn_top_w",     34*FT/2,  180f)
        // LH-206: 36ft deep → stub = 36ft/2 = 5.49 m
        bi("LH-206",        "jn_top_w",     36*FT/2,  180f)
        // Washroom: 9 m wide → stub = 4.5 m
        bi("Washroom",      "jn_top_w",     4.5f,     180f)
        // jn_top_w → jn_top_mid: 9 + 6 = 15 m (map annotations)
        bi("jn_top_w",      "jn_top_mid",   15.0f,     90f, "Staff Room on your right")
        // LH-205: 26ft deep → stub = 26ft/2 = 3.96 m
        bi("LH-205",        "jn_top_mid",   26*FT/2,    0f)
        // Staff Room: 27ft deep → stub = 27ft/2 = 4.11 m
        bi("Staff Room",    "jn_top_mid",   27*FT/2,    0f)
        // Staff WC: stub = 2.0 m
        bi("Staff WC",      "jn_top_mid",   2.0f,       0f)
        // jn_top_mid → jn_top_stair: 3.5 + 6 + 9 = 18.5 m (map annotations)
        bi("jn_top_mid",    "jn_top_stair", 18.5f,     90f, "Lift on your right")
        // Stairs (East): 7 m from east wall
        bi("Stairs (East)", "jn_top_stair", 7.0f,     180f)
        // Lift: 7.5 m from east wall
        bi("Lift",          "jn_top_stair", 7.5f,     180f)

        // ── West vertical corridor (north–south) ──────────────────────────────
        // jn_top_w → jn_l208: 2 m corridor gap
        bi("jn_top_w",      "jn_l208",      2.0f,     180f)
        // L-208: 26ft E-W depth → stub = 26ft/2 = 3.96 m (west side, heading east)
        bi("L-208",         "jn_l208",      26*FT/2,   90f)
        // L-213: 29ft E-W depth → stub = 29ft/2 = 4.42 m (east side, heading west)
        bi("L-213",         "jn_l208",      29*FT/2,  270f)
        // jn_l208 → jn_l209: L-208 N-S height = 29ft = 8.84 m
        bi("jn_l208",       "jn_l209",      29*FT,    180f)
        // L-209: 26ft E-W depth → stub = 26ft/2 = 3.96 m (west side)
        bi("L-209",         "jn_l209",      26*FT/2,   90f)
        // L-212: 29ft E-W depth → stub = 29ft/2 = 4.42 m (east side)
        bi("L-212",         "jn_l209",      29*FT/2,  270f)
        // jn_l209 → jn_l210: L-209 N-S height = 29ft = 8.84 m
        bi("jn_l209",       "jn_l210",      29*FT,    180f)
        // L-210: 36ft E-W depth → stub = 36ft/2 = 5.49 m (west side)
        bi("L-210",         "jn_l210",      36*FT/2,   90f)
        // L-211: 26ft E-W depth → stub = 26ft/2 = 3.96 m (east side)
        bi("L-211",         "jn_l210",      26*FT/2,  270f)
        // jn_l210 → jn_lift_w: 4.4 m (map annotation)
        bi("jn_l210",       "jn_lift_w",    4.4f,     180f)
        // Stairs (West): staircase 10 m wide → stub = 5.0 m
        bi("Stairs (West)", "jn_lift_w",    5.0f,      90f)
        // Balcony: extends west → stub = 9.0 m
        bi("Balcony",       "jn_l210",      9.0f,      90f)

        // ── South corridor (east–west, LH row) ───────────────────────────────
        // jn_l208 → jn_lh204: 9 m (map annotation, first north-corridor segment)
        bi("jn_l208",       "jn_lh204",     9.0f,      90f, "Staircase on your left")
        // LH-204: 36ft deep → stub = 36ft/2 = 5.49 m
        bi("LH-204",        "jn_lh204",     36*FT/2,    0f)
        // jn_lh204 → jn_lh203: LH-204 width = 26ft = 7.92 m
        bi("jn_lh204",      "jn_lh203",     26*FT,     90f)
        // LH-203: 33ft deep → stub = 33ft/2 = 5.03 m
        bi("LH-203",        "jn_lh203",     33*FT/2,    0f)
        // jn_lh203 → jn_lh202: LH-203 width = 26ft = 7.92 m
        bi("jn_lh203",      "jn_lh202",     26*FT,     90f)
        // LH-202: 26ft deep → stub = 26ft/2 = 3.96 m
        bi("LH-202",        "jn_lh202",     26*FT/2,    0f)
        // jn_lh202 → jn_lh201: LH-202 width = 33ft = 10.06 m
        bi("jn_lh202",      "jn_lh201",     33*FT,     90f)
        // LH-201: 33ft deep → stub = 33ft/2 = 5.03 m
        bi("LH-201",        "jn_lh201",     33*FT/2,    0f)
        // jn_lh201 → jn_lounge: LH-201 width = 26ft = 7.92 m
        bi("jn_lh201",      "jn_lounge",    26*FT,     90f)
        // Library: 8ft deep → stub = 8ft/2 = 1.22 m
        bi("Library",       "jn_lounge",    8*FT/2,   180f)
        // Student Lounge: 25ft deep → stub = 25ft/2 = 3.81 m
        bi("Student Lounge","jn_lounge",    25*FT/2,    0f)
        // jn_lounge → jn_top_stair: Student Lounge width = 35ft = 10.67 m (north)
        bi("jn_lounge",     "jn_top_stair", 35*FT,      0f, "Lift ahead")

        // ── Cross-corridors (north–south) ─────────────────────────────────────
        // jn_lh203 ↔ jn_top_mid: LH-203 depth = 33ft = 10.06 m
        bi("jn_lh203",      "jn_top_mid",   33*FT,      0f)
        // jn_lh202 ↔ jn_top_mid: LH-202 depth = 26ft = 7.92 m
        bi("jn_lh202",      "jn_top_mid",   26*FT,      0f)
        // jn_lh201 ↔ jn_top_stair: LH-201 depth = 33ft = 10.06 m
        bi("jn_lh201",      "jn_top_stair", 33*FT,      0f)
    }

    private val adjacencyList: Map<String, List<MapEdge>> = edges.groupBy { it.fromId }

    fun calculateShortestPath(startId: String, destId: String): RouteResult? {
        val actualStartId = resolveLocation(startId) ?: startId
        val actualDestId  = resolveLocation(destId)  ?: destId
        val startNode = nodesById[actualStartId] ?: return null
        val destNode  = nodesById[actualDestId]  ?: return null

        if (actualStartId == actualDestId) {
            return RouteResult(
                startNode = startNode,
                destinationNode = destNode,
                totalDistanceMeters = 0f,
                pathNodes = listOf(startNode),
                steps = listOf(RouteStep("You are already at ${destNode.name}.", 0f, 0f, destNode.name)),
            )
        }

        val dist     = mutableMapOf<String, Float>().withDefault { Float.POSITIVE_INFINITY }
        val prevEdge = mutableMapOf<String, MapEdge>()
        val pq       = PriorityQueue<Pair<String, Float>>(compareBy { it.second })

        dist[actualStartId] = 0f
        pq.add(actualStartId to 0f)

        while (pq.isNotEmpty()) {
            val (curId, curDist) = pq.poll() ?: break
            if (curDist > dist.getValue(curId)) continue
            if (curId == actualDestId) break
            for (edge in adjacencyList[curId] ?: emptyList()) {
                val newDist = curDist + edge.distanceMeters
                if (newDist < dist.getValue(edge.toId)) {
                    dist[edge.toId] = newDist
                    prevEdge[edge.toId] = edge
                    pq.add(edge.toId to newDist)
                }
            }
        }

        if (!prevEdge.containsKey(actualDestId)) return null

        val edgePath = mutableListOf<MapEdge>()
        var cur = actualDestId
        while (cur != actualStartId) {
            val e = prevEdge[cur] ?: break
            edgePath.add(0, e)
            cur = e.fromId
        }

        val pathNodes = mutableListOf(startNode)
        for (e in edgePath) nodesById[e.toId]?.let { pathNodes.add(it) }

        return RouteResult(
            startNode = startNode,
            destinationNode = destNode,
            totalDistanceMeters = dist.getValue(actualDestId),
            pathNodes = pathNodes,
            steps = generateSteps(edgePath, destNode.name),
        )
    }

    private fun generateSteps(edgePath: List<MapEdge>, destinationName: String): List<RouteStep> {
        if (edgePath.isEmpty()) return emptyList()
        val steps = mutableListOf<RouteStep>()
        for (i in edgePath.indices) {
            val edge = edgePath[i]
            val targetName = nodesById[edge.toId]?.name ?: edge.toId
            val instruction = if (i == 0) {
                "Walk straight for %.1f metres.".format(edge.distanceMeters)
            } else {
                val turn = normalizeAngle(edge.headingDegrees - edgePath[i - 1].headingDegrees)
                when {
                    turn in -30f..30f   -> "Continue straight for %.1f metres.".format(edge.distanceMeters)
                    turn in 30f..150f   -> "Turn right, then walk %.1f metres.".format(edge.distanceMeters)
                    turn in -150f..-30f -> "Turn left, then walk %.1f metres.".format(edge.distanceMeters)
                    else                -> "Turn around, then walk %.1f metres.".format(edge.distanceMeters)
                }
            }
            steps.add(RouteStep(instruction, edge.distanceMeters, edge.headingDegrees, targetName))
        }
        steps.add(RouteStep("You have arrived at $destinationName.", 0f, edgePath.last().headingDegrees, destinationName))
        return steps
    }

    private fun normalizeAngle(angle: Float): Float {
        var a = (angle % 360f + 360f) % 360f
        if (a > 180f) a -= 360f
        return a
    }
}
