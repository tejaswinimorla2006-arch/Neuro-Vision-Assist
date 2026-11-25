"""
floor_map.py  –  ISE 2nd Floor, CMR Institute of Technology

All room dimensions taken directly from the map image (in feet).
1 ft = 0.3048 m  (exact).

Room dimension convention:
  "width"  = dimension ALONG the corridor  → determines junction spacing
  "depth"  = dimension PERPENDICULAR to corridor → door stub = depth / 2

Map layout (North = top):

  NORTH CORRIDOR (east–west):
    [LH-207 26×34ft][LH-206 26×36ft][Washroom 9m] ─[jn_top_w]─
    ─ 15m ─[jn_top_mid]─ 18.5m ─[jn_top_stair]
    LH-205 36×26ft / Staff Room 51×27ft / Staff WC (small)
    Lift: 7.5m stub,  Stairs(East): 7m stub

  WEST VERTICAL CORRIDOR (north–south from jn_top_w):
    [jn_top_w]─2m─[jn_l208]─8.839m─[jn_l209]─8.839m─[jn_l210]─4.4m─[jn_lift_w]
    L-208 29×26ft (W) / L-213 26×29ft (E)  at jn_l208
    L-209 29×26ft (W) / L-212 26×29ft (E)  at jn_l209
    L-210 26×36ft (W) / L-211 36×26ft (E)  at jn_l210
    Stairs(West) 10m wide → stub 5m,  Balcony stub 9m

  SOUTH CORRIDOR (east–west — west end connects to jn_l208):
    [jn_l208]─9m─[jn_lh204]─7.925m─[jn_lh203]─7.925m─[jn_lh202]
    ─10.058m─[jn_lh201]─7.925m─[jn_lounge]
    LH-204 26×36ft / LH-203 26×33ft / LH-202 33×26ft / LH-201 26×33ft
    Library 28×8ft / Student Lounge 35×25ft
    jn_lounge ─10.668m north─ jn_top_stair

  CROSS-CORRIDORS (north–south):
    jn_lh203 ↔ jn_top_mid:   33ft = 10.058 m
    jn_lh202 ↔ jn_top_mid:   26ft =  7.925 m
    jn_lh201 ↔ jn_top_stair: 33ft = 10.058 m

Heading: 0°=North  90°=East  180°=South  270°=West
"""

FT = 0.3048  # feet → metres (exact)

# ── Nodes ──────────────────────────────────────────────────────────────────────
NODES = {
    "lh201":        {"label": "LH-201",             "type": "room"},
    "lh202":        {"label": "LH-202",             "type": "room"},
    "lh203":        {"label": "LH-203",             "type": "room"},
    "lh204":        {"label": "LH-204",             "type": "room"},
    "lh205":        {"label": "LH-205",             "type": "room"},
    "lh206":        {"label": "LH-206",             "type": "room"},
    "lh207":        {"label": "LH-207",             "type": "room"},
    "l208":         {"label": "L-208",              "type": "lab"},
    "l209":         {"label": "L-209",              "type": "lab"},
    "l210":         {"label": "L-210",              "type": "lab"},
    "l211":         {"label": "L-211",              "type": "lab"},
    "l212":         {"label": "L-212",              "type": "lab"},
    "l213":         {"label": "L-213",              "type": "lab"},
    "staff_room":   {"label": "Staff Room",         "type": "staffroom"},
    "staff_wc":     {"label": "Staff Washroom",     "type": "washroom"},
    "washroom":     {"label": "Washroom",           "type": "washroom"},
    "library":      {"label": "Department Library", "type": "library"},
    "lounge":       {"label": "Student Lounge",     "type": "lounge"},
    "balcony":      {"label": "Balcony",            "type": "balcony"},
    "lift":         {"label": "Lift",               "type": "lift"},
    "stairs_west":  {"label": "Stairs (West)",      "type": "staircase"},
    "stairs_east":  {"label": "Stairs (East)",      "type": "staircase"},
    "jn_top_w":     {"label": "North-West Junction",         "type": "junction"},
    "jn_top_mid":   {"label": "North Corridor Mid Junction", "type": "junction"},
    "jn_top_stair": {"label": "North-East Junction",         "type": "junction"},
    "jn_lh204":     {"label": "Junction at LH-204",          "type": "junction"},
    "jn_lh203":     {"label": "Junction at LH-203",          "type": "junction"},
    "jn_lh202":     {"label": "Junction at LH-202",          "type": "junction"},
    "jn_lh201":     {"label": "Junction at LH-201",          "type": "junction"},
    "jn_lounge":    {"label": "Junction at Lounge",          "type": "junction"},
    "jn_l208":      {"label": "Junction at L-208/L-213",     "type": "junction"},
    "jn_l209":      {"label": "Junction at L-209/L-212",     "type": "junction"},
    "jn_l210":      {"label": "Junction at L-210/L-211",     "type": "junction"},
    "jn_lift_w":    {"label": "West Stair/Lift Junction",    "type": "junction"},
}

# ── Edges ──────────────────────────────────────────────────────────────────────
# Stored once; path_planner.py adds the reverse automatically.
# distance = metres derived from map feet dimensions (×0.3048).
# heading  = compass bearing travelling FROM → TO.
EDGES = [

    # ══ NORTH CORRIDOR (east–west) ════════════════════════════════════════════
    # LH-207: 26×34 ft → depth=34ft → stub = 34ft/2 = 5.182 m
    {"from": "lh207",       "to": "jn_top_w",     "distance": round(34*FT/2, 3), "direction": "straight", "heading": 180, "landmark": ""},
    # LH-206: 26×36 ft → depth=36ft → stub = 36ft/2 = 5.486 m
    {"from": "lh206",       "to": "jn_top_w",     "distance": round(36*FT/2, 3), "direction": "straight", "heading": 180, "landmark": ""},
    # Washroom: 9 m wide (annotated in metres) → stub = 9/2 = 4.5 m
    {"from": "washroom",    "to": "jn_top_w",     "distance": 4.5,               "direction": "straight", "heading": 180, "landmark": ""},
    # North corridor spine: 9m + 6m = 15.0 m  (from map annotations)
    {"from": "jn_top_w",    "to": "jn_top_mid",   "distance": 15.0,              "direction": "straight", "heading": 90,  "landmark": "Staff Room on your right"},
    # LH-205: 36×26 ft → depth=26ft → stub = 26ft/2 = 3.962 m
    {"from": "lh205",       "to": "jn_top_mid",   "distance": round(26*FT/2, 3), "direction": "straight", "heading": 0,   "landmark": ""},
    # Staff Room: 51×27 ft → depth=27ft → stub = 27ft/2 = 4.115 m
    {"from": "staff_room",  "to": "jn_top_mid",   "distance": round(27*FT/2, 3), "direction": "straight", "heading": 0,   "landmark": ""},
    # Staff WC: small room → stub = 2.0 m
    {"from": "staff_wc",    "to": "jn_top_mid",   "distance": 2.0,               "direction": "straight", "heading": 0,   "landmark": ""},
    # North corridor: 3.5m + 6m + 9m = 18.5 m  (from map annotations)
    {"from": "jn_top_mid",  "to": "jn_top_stair", "distance": 18.5,              "direction": "straight", "heading": 90,  "landmark": "Lift on your right"},
    # Stairs (East): 7 m stub  (annotated on map)
    {"from": "stairs_east", "to": "jn_top_stair", "distance": 7.0,               "direction": "straight", "heading": 180, "landmark": ""},
    # Lift: 7.5 m stub  (annotated on map)
    {"from": "lift",        "to": "jn_top_stair", "distance": 7.5,               "direction": "straight", "heading": 180, "landmark": ""},

    # ══ WEST VERTICAL CORRIDOR (north–south) ══════════════════════════════════
    # Gap from jn_top_w south to first lab junction: 2.0 m
    {"from": "jn_top_w",   "to": "jn_l208",      "distance": 2.0,               "direction": "straight", "heading": 180, "landmark": ""},
    # L-208: 29×26 ft → depth(E-W)=26ft → stub = 26ft/2 = 3.962 m  (west side)
    {"from": "l208",        "to": "jn_l208",      "distance": round(26*FT/2, 3), "direction": "straight", "heading": 90,  "landmark": ""},
    # L-213: 26×29 ft → depth(E-W)=29ft → stub = 29ft/2 = 4.420 m  (east side)
    {"from": "l213",        "to": "jn_l208",      "distance": round(29*FT/2, 3), "direction": "straight", "heading": 270, "landmark": ""},
    # jn_l208→jn_l209: L-208 N-S height = 29ft = 8.839 m
    {"from": "jn_l208",     "to": "jn_l209",      "distance": round(29*FT, 3),   "direction": "straight", "heading": 180, "landmark": ""},
    # L-209: 29×26 ft → depth(E-W)=26ft → stub = 26ft/2 = 3.962 m  (west side)
    {"from": "l209",        "to": "jn_l209",      "distance": round(26*FT/2, 3), "direction": "straight", "heading": 90,  "landmark": ""},
    # L-212: 26×29 ft → depth(E-W)=29ft → stub = 29ft/2 = 4.420 m  (east side)
    {"from": "l212",        "to": "jn_l209",      "distance": round(29*FT/2, 3), "direction": "straight", "heading": 270, "landmark": ""},
    # jn_l209→jn_l210: L-209 N-S height = 29ft = 8.839 m
    {"from": "jn_l209",     "to": "jn_l210",      "distance": round(29*FT, 3),   "direction": "straight", "heading": 180, "landmark": ""},
    # L-210: 26×36 ft → depth(E-W)=36ft → stub = 36ft/2 = 5.486 m  (west side)
    {"from": "l210",        "to": "jn_l210",      "distance": round(36*FT/2, 3), "direction": "straight", "heading": 90,  "landmark": ""},
    # L-211: 36×26 ft → depth(E-W)=26ft → stub = 26ft/2 = 3.962 m  (east side)
    {"from": "l211",        "to": "jn_l210",      "distance": round(26*FT/2, 3), "direction": "straight", "heading": 270, "landmark": ""},
    # jn_l210→jn_lift_w: 4.4 m  (annotated on map)
    {"from": "jn_l210",     "to": "jn_lift_w",    "distance": 4.4,               "direction": "straight", "heading": 180, "landmark": ""},
    # Stairs (West): staircase 10 m wide → stub = 5.0 m
    {"from": "stairs_west", "to": "jn_lift_w",    "distance": 5.0,               "direction": "straight", "heading": 90,  "landmark": ""},
    # Balcony: extends west → stub = 9.0 m
    {"from": "balcony",     "to": "jn_l210",      "distance": 9.0,               "direction": "straight", "heading": 90,  "landmark": ""},

    # ══ SOUTH CORRIDOR (east–west, LH row) ════════════════════════════════════
    # West end of south corridor connects to jn_l208 (NOT jn_top_w)
    # jn_l208→jn_lh204: 9 m  (map annotation)
    {"from": "jn_l208",     "to": "jn_lh204",     "distance": 9.0,               "direction": "straight", "heading": 90,  "landmark": "Staircase on your left"},
    # LH-204: 26×36 ft → depth=36ft → stub = 36ft/2 = 5.486 m
    {"from": "lh204",       "to": "jn_lh204",     "distance": round(36*FT/2, 3), "direction": "straight", "heading": 0,   "landmark": ""},
    # jn_lh204→jn_lh203: LH-204 width = 26ft = 7.925 m
    {"from": "jn_lh204",    "to": "jn_lh203",     "distance": round(26*FT, 3),   "direction": "straight", "heading": 90,  "landmark": ""},
    # LH-203: 26×33 ft → depth=33ft → stub = 33ft/2 = 5.029 m
    {"from": "lh203",       "to": "jn_lh203",     "distance": round(33*FT/2, 3), "direction": "straight", "heading": 0,   "landmark": ""},
    # jn_lh203→jn_lh202: LH-203 width = 26ft = 7.925 m
    {"from": "jn_lh203",    "to": "jn_lh202",     "distance": round(26*FT, 3),   "direction": "straight", "heading": 90,  "landmark": ""},
    # LH-202: 33×26 ft → depth=26ft → stub = 26ft/2 = 3.962 m
    {"from": "lh202",       "to": "jn_lh202",     "distance": round(26*FT/2, 3), "direction": "straight", "heading": 0,   "landmark": ""},
    # jn_lh202→jn_lh201: LH-202 width = 33ft = 10.058 m
    {"from": "jn_lh202",    "to": "jn_lh201",     "distance": round(33*FT, 3),   "direction": "straight", "heading": 90,  "landmark": ""},
    # LH-201: 26×33 ft → depth=33ft → stub = 33ft/2 = 5.029 m
    {"from": "lh201",       "to": "jn_lh201",     "distance": round(33*FT/2, 3), "direction": "straight", "heading": 0,   "landmark": ""},
    # jn_lh201→jn_lounge: LH-201 width = 26ft = 7.925 m
    {"from": "jn_lh201",    "to": "jn_lounge",    "distance": round(26*FT, 3),   "direction": "straight", "heading": 90,  "landmark": ""},
    # Library: 28×8 ft → depth=8ft → stub = 8ft/2 = 1.219 m
    {"from": "library",     "to": "jn_lounge",    "distance": round(8*FT/2, 3),  "direction": "straight", "heading": 180, "landmark": ""},
    # Student Lounge: 35×25 ft → depth=25ft → stub = 25ft/2 = 3.810 m
    {"from": "lounge",      "to": "jn_lounge",    "distance": round(25*FT/2, 3), "direction": "straight", "heading": 0,   "landmark": ""},
    # jn_lounge→jn_top_stair: Lounge width = 35ft = 10.668 m  (north cross-corridor)
    {"from": "jn_lounge",   "to": "jn_top_stair", "distance": round(35*FT, 3),   "direction": "straight", "heading": 0,   "landmark": "Lift ahead"},

    # ══ CROSS-CORRIDORS (north–south) ═════════════════════════════════════════
    # jn_lh203↔jn_top_mid:   LH-203 depth = 33ft = 10.058 m
    {"from": "jn_lh203",    "to": "jn_top_mid",   "distance": round(33*FT, 3),   "direction": "straight", "heading": 0,   "landmark": ""},
    # jn_lh202↔jn_top_mid:   LH-202 depth = 26ft = 7.925 m
    {"from": "jn_lh202",    "to": "jn_top_mid",   "distance": round(26*FT, 3),   "direction": "straight", "heading": 0,   "landmark": ""},
    # jn_lh201↔jn_top_stair: LH-201 depth = 33ft = 10.058 m
    {"from": "jn_lh201",    "to": "jn_top_stair", "distance": round(33*FT, 3),   "direction": "straight", "heading": 0,   "landmark": ""},
]

# ── Aliases (voice → node_id) ──────────────────────────────────────────────────
ALIASES = {
    "lh 201": "lh201", "lecture hall 201": "lh201", "hall 201": "lh201",
    "lh 202": "lh202", "lecture hall 202": "lh202", "hall 202": "lh202",
    "lh 203": "lh203", "lecture hall 203": "lh203", "hall 203": "lh203",
    "lh 204": "lh204", "lecture hall 204": "lh204", "hall 204": "lh204",
    "lh 205": "lh205", "lecture hall 205": "lh205", "hall 205": "lh205",
    "lh 206": "lh206", "lecture hall 206": "lh206", "hall 206": "lh206",
    "lh 207": "lh207", "lecture hall 207": "lh207", "hall 207": "lh207",
    "lh201": "lh201", "lh202": "lh202", "lh203": "lh203", "lh204": "lh204",
    "lh205": "lh205", "lh206": "lh206", "lh207": "lh207",
    "201": "lh201", "202": "lh202", "203": "lh203", "204": "lh204",
    "205": "lh205", "206": "lh206", "207": "lh207",
    "l 208": "l208", "lab 208": "l208", "laboratory 208": "l208",
    "l 209": "l209", "lab 209": "l209", "laboratory 209": "l209",
    "l 210": "l210", "lab 210": "l210", "laboratory 210": "l210",
    "l 211": "l211", "lab 211": "l211", "laboratory 211": "l211",
    "l 212": "l212", "lab 212": "l212", "laboratory 212": "l212",
    "l 213": "l213", "lab 213": "l213", "laboratory 213": "l213",
    "l208": "l208", "l209": "l209", "l210": "l210",
    "l211": "l211", "l212": "l212", "l213": "l213",
    "208": "l208", "209": "l209", "210": "l210",
    "211": "l211", "212": "l212", "213": "l213",
    "staff":              "staff_room",
    "staffroom":          "staff_room",
    "staff room":         "staff_room",
    "staff washroom":     "staff_wc",
    "staff toilet":       "staff_wc",
    "ladies washroom":    "staff_wc",
    "toilet":             "washroom",
    "restroom":           "washroom",
    "dept library":       "library",
    "department library": "library",
    "ise library":        "library",
    "student lounge":     "lounge",
    "common room":        "lounge",
    "balcony":            "balcony",
    "elevator":           "lift",
    "west stairs":        "stairs_west",
    "east stairs":        "stairs_east",
    "staircase":          "stairs_west",
    "stairs":             "stairs_west",
    "two oh one":   "lh201", "two zero one":   "lh201",
    "two oh two":   "lh202", "two zero two":   "lh202",
    "two oh three": "lh203", "two zero three": "lh203",
    "two oh four":  "lh204", "two zero four":  "lh204",
    "two oh five":  "lh205", "two zero five":  "lh205",
    "two oh six":   "lh206", "two zero six":   "lh206",
    "two oh seven": "lh207", "two zero seven": "lh207",
    "two oh eight": "l208",  "two zero eight": "l208",
    "two oh nine":  "l209",  "two zero nine":  "l209",
    "two one oh":   "l210",  "two one zero":   "l210",
    "two one one":  "l211",
    "two one two":  "l212",
    "two one three":"l213",
    "lh two oh one":   "lh201", "lh two zero one":   "lh201",
    "lh two oh two":   "lh202", "lh two zero two":   "lh202",
    "lh two oh three": "lh203", "lh two zero three": "lh203",
    "lh two oh four":  "lh204", "lh two zero four":  "lh204",
    "lh two oh five":  "lh205", "lh two zero five":  "lh205",
    "lh two oh six":   "lh206", "lh two zero six":   "lh206",
    "lh two oh seven": "lh207", "lh two zero seven": "lh207",
}
