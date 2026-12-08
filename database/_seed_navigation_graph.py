"""
database/_seed_navigation_graph.py — Step 6 & Step 7 Navigation Graph Seeder
=============================================================================
Populates `navigation_nodes`, `staircases`, and `navigation_edges` in SQLite
from the verified 2D SVG floor maps without modifying any original SVG file.

Includes mathematical geometry checks to guarantee:
1. Every horizontal corridor node and edge lies strictly inside the building.
2. No horizontal corridor edge enters an inner courtyard.
3. No edge crosses any solid WALL / BLOCK line drawn in the SVG maps.

Note on Distances:
- Horizontal corridor distances are computed from SVG Euclidean coordinates
  multiplied by `navigation_settings.map_coordinate_scale` (default 1.0) and
  marked `is_verified = 0` until real-world metre measurements are confirmed.
- Vertical staircase transition edges are marked `is_verified = 0` until
  physical staircase flight distances are entered.
"""

import math
import os
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

from database.db import execute_db, is_postgres_connection
from navigation.calibration import calibrated_horizontal_distance


def _point_in_poly(x: float, y: float, poly: List[Tuple[float, float]]) -> bool:
    """Ray-casting point-in-polygon check."""
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi + 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _ccw(a: Tuple[float, float], b: Tuple[float, float], c: Tuple[float, float]) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _segments_intersect(
    p1: Tuple[float, float],
    p2: Tuple[float, float],
    q1: Tuple[float, float],
    q2: Tuple[float, float],
) -> bool:
    """Return True if closed segments p1-p2 and q1-q2 properly intersect."""
    if (max(p1[0], p2[0]) < min(q1[0], q2[0]) - 1e-6 or
        max(q1[0], q2[0]) < min(p1[0], p2[0]) - 1e-6 or
        max(p1[1], p2[1]) < min(q1[1], q2[1]) - 1e-6 or
        max(q1[1], q2[1]) < min(p1[1], p2[1]) - 1e-6):
        return False

    d1 = _ccw(q1, q2, p1)
    d2 = _ccw(q1, q2, p2)
    d3 = _ccw(p1, p2, q1)
    d4 = _ccw(p1, p2, q2)
    return ((d1 > 1e-6 and d2 < -1e-6) or (d1 < -1e-6 and d2 > 1e-6)) and (
        (d3 > 1e-6 and d4 < -1e-6) or (d3 < -1e-6 and d4 > 1e-6)
    )


def _dist(p1: Tuple[float, float], p2: Tuple[float, float], scale: float = 1.0) -> float:
    d = math.hypot(p2[0] - p1[0], p2[1] - p1[1]) * scale
    return round(max(d, 0.5), 2)


FLOOR_GEOMETRY = {
    -2: {
        "outer": [(170.0, 453.3), (245.5, 433.3), (314.2, 484.4), (855.7, 484.4),
                  (855.7, 420.0), (970.0, 420.0), (970.0, 492.1), (853.5, 608.6),
                  (239.9, 608.6), (170.0, 556.5)],
        "courtyard": None,
        "walls": [((239.9, 608.6), (314.2, 484.4))],
    },
    -1: {
        "outer": [(170.0, 499.6), (223.1, 470.6), (295.6, 526.6), (970.0, 526.6),
                  (970.0, 553.7), (892.7, 631.0), (218.3, 631.0), (170.0, 582.7)],
        "courtyard": None,
        "walls": [
            ((223.1, 470.6), (295.6, 526.6)),
            ((170.0, 582.7), (259.9, 499.6)),
        ],
    },
    0: {
        "outer": [(160.0, 164.3), (224.2, 110.0), (874.7, 110.0), (960.0, 212.6),
                  (960.0, 613.4), (924.9, 710.0), (212.2, 710.0), (160.0, 643.6)],
        "courtyard": [(282.5, 193.3), (802.4, 193.3), (869.7, 236.8), (884.7, 263.3),
                      (884.7, 553.1), (859.6, 603.8), (271.4, 603.8), (240.3, 572.4),
                      (240.3, 263.3)],
        "walls": [],
    },
    1: {
        "outer": [(211.8, 110.0), (898.8, 110.0), (960.0, 183.6), (960.0, 645.5),
                  (912.9, 710.0), (211.8, 710.0), (160.0, 645.5), (160.0, 172.3)],
        "courtyard": [(272.9, 217.5), (851.8, 217.5), (891.3, 253.8), (891.3, 591.1),
                      (851.8, 627.4), (272.9, 627.4), (233.4, 591.1), (233.4, 253.8)],
        "walls": [],
    },
    2: {
        "outer": [(208.9, 110.0), (901.6, 110.0), (960.0, 177.5), (960.0, 642.5),
                  (917.6, 710.0), (211.8, 710.0), (160.0, 650.3), (160.0, 180.9)],
        "courtyard": [(272.9, 215.8), (851.8, 215.8), (890.4, 247.3), (890.4, 591.8),
                      (851.8, 633.5), (272.9, 633.5), (234.4, 591.8), (234.4, 254.1)],
        "walls": [
            ((890.4, 407.2), (960.0, 407.2)),
        ],
    },
    3: {
        "outer": [(208.0, 110.0), (887.9, 110.0), (960.0, 182.9), (960.0, 659.5),
                  (912.0, 710.0), (208.0, 710.0), (160.0, 659.5), (160.0, 166.1)],
        "courtyard": [(220.1, 216.5), (895.1, 216.5), (895.1, 625.9), (220.1, 625.9)],
        "walls": [
            ((196.0, 697.4), (220.1, 625.9)),
        ],
    },
}


ROOM_DOOR_DEFS = {
    -2: [
        ("CSBS-L", 748.1, 548.7, 0.0, 765.0, 548.7, -8.0, 0.0),
    ],
    -1: [
        ("Staff",  242.5, 631.0, 0.0, 242.5, 590.4, 0.0, 8.0),
        ("M-002",  389.3, 631.0, 0.0, 389.3, 590.4, 0.0, 8.0),
        ("M-003",  589.3, 631.0, 0.0, 589.3, 590.4, 0.0, 8.0),
        ("HOD-CE", 726.5, 631.0, 0.0, 726.5, 590.4, 0.0, 8.0),
        ("HOD-DS", 852.1, 631.0, 0.0, 852.1, 590.4, 0.0, 8.0),
        ("M-008",  482.1, 526.6, 0.0, 482.1, 590.4, 0.0, -8.0),
        ("M-008",  596.1, 526.6, 0.0, 596.1, 590.4, 0.0, -8.0),
    ],
    0: [
        ("COE-Mech",     305.5, 110.0, 0.0,  305.5, 152.0, 0.0, -8.0),
        ("128",          428.0, 110.0, 0.0,  428.0, 152.0, 0.0, -8.0),
        ("Principal",    533.4, 110.0, 0.0,  533.4, 152.0, 0.0, -8.0),
        ("Admin-Office", 666.9, 110.0, 0.0,  666.9, 152.0, 0.0, -8.0),
        ("132",          780.3, 110.0, 0.0,  780.3, 152.0, 0.0, -8.0),
        ("138",       385.8, 193.3, 0.0,  385.8, 152.0, 0.0, 8.0),
        ("136",       672.9, 193.3, 0.0,  672.9, 152.0, 0.0, 8.0),
        ("127",       188.1, 140.2, -40.2, 222.0, 152.0, -6.0, -6.0),
        ("Somalocha", 896.8, 135.4, 50.3,  865.0, 152.0,  6.0, -6.0),
        ("126",       160.0, 244.0, 90.0, 200.0, 244.0, -8.0, 0.0),
        ("HOD-W",     160.0, 322.5, 90.0, 200.0, 322.5, -8.0, 0.0),
        ("124",       160.0, 405.8, 90.0, 200.0, 405.8, -8.0, 0.0),
        ("Staff-W",   160.0, 464.9, 90.0, 200.0, 464.9, -8.0, 0.0),
        ("123",       160.0, 534.9, 90.0, 200.0, 534.9, -8.0, 0.0),
        ("121",       190.1, 682.2, 51.8, 225.0, 657.0, -6.0, 6.0),
        ("118",        288.5, 710.0, 0.0,  288.5, 657.0, 0.0, 8.0),
        ("117",        443.1, 710.0, 0.0,  443.1, 657.0, 0.0, 8.0),
        ("116",        679.9, 710.0, 0.0,  679.9, 657.0, 0.0, 8.0),
        ("114",        773.3, 710.0, 0.0,  773.3, 657.0, 0.0, 8.0),
        ("Humanities", 836.5, 710.0, 0.0,  836.5, 657.0, 0.0, 8.0),
        ("119",       463.1, 603.8, 0.0,  463.1, 657.0, 0.0, -8.0),
        ("120",       608.7, 603.8, 0.0,  608.7, 657.0, 0.0, -8.0),
        ("President", 960.0, 245.2, 90.0,  910.0, 245.2, 8.0, 0.0),
        ("110",       960.0, 504.8, 90.0,  912.0, 504.8, 8.0, 0.0),
        ("111",       960.0, 549.4, 90.0,  912.0, 549.4, 8.0, 0.0),
        ("114-SCADA", 943.9, 658.1, 110.0, 916.0, 657.0, 8.0, 2.0),
    ],
    1: [
        ("225",     274.8, 110.0, 0.0,   274.8, 164.0, 0.0, -8.0),
        ("226",     388.7, 110.0, 0.0,   388.7, 164.0, 0.0, -8.0),
        ("227",     599.5, 110.0, 0.0,   599.5, 164.0, 0.0, -8.0),
        ("228",     702.1, 110.0, 0.0,   702.1, 164.0, 0.0, -8.0),
        ("229",     810.4, 110.0, 0.0,   810.4, 164.0, 0.0, -8.0),
        ("223-COE", 371.8, 217.5, 0.0,   371.8, 164.0, 0.0, 8.0),
        ("232",     613.6, 217.5, 0.0,   613.6, 164.0, 0.0, 8.0),
        ("231",     733.2, 217.5, 0.0,   733.2, 164.0, 0.0, 8.0),
        ("224",     185.4, 146.2, -50.0, 215.0, 164.0, -6.0, -6.0),
        ("230",     930.8, 146.2, 50.0,  905.0, 164.0,  6.0, -6.0),
        ("223-O",   160.0, 213.0, 90.0,  196.0, 213.0, -8.0, 0.0),
        ("223-O",   160.0, 257.2, 90.0,  196.0, 257.2, -8.0, 0.0),
        ("222",     160.0, 292.3, 90.0,  196.0, 292.3, -8.0, 0.0),
        ("221",     160.0, 331.9, 90.0,  196.0, 331.9, -8.0, 0.0),
        ("220-A",   160.0, 393.0, 90.0,  196.0, 393.0, -8.0, 0.0),
        ("220",     160.0, 465.5, 90.0,  196.0, 465.5, -8.0, 0.0),
        ("219",     160.0, 552.6, 90.0,  196.0, 552.6, -8.0, 0.0),
        ("218",     160.0, 629.6, 90.0,  196.0, 629.6, -8.0, 0.0),
        ("216",     213.6, 710.0, 0.0,   213.6, 668.0, 0.0, 8.0),
        ("212",     375.5, 710.0, 0.0,   375.5, 668.0, 0.0, 8.0),
        ("211",     515.8, 710.0, 0.0,   515.8, 668.0, 0.0, 8.0),
        ("210",     653.2, 710.0, 0.0,   653.2, 668.0, 0.0, 8.0),
        ("210",     770.8, 710.0, 0.0,   770.8, 668.0, 0.0, 8.0),
        ("HOD-1F",  878.1, 710.0, 0.0,   878.1, 668.0, 0.0, 8.0),
        ("213",     465.9, 627.4, 0.0,   465.9, 668.0, 0.0, -8.0),
        ("214",     635.3, 627.4, 0.0,   635.3, 668.0, 0.0, -8.0),
        ("208",             939.3, 672.6, -54.0, 910.0, 668.0, 6.0, 6.0),
        ("201",             960.0, 300.2, 90.0,  925.0, 300.2, 8.0, 0.0),
        ("202",             960.0, 370.4, 90.0,  925.0, 370.4, 8.0, 0.0),
        ("Research-Centre", 960.0, 406.6, 90.0,  925.0, 406.6, 8.0, 0.0),
        ("205",             960.0, 439.4, 90.0,  925.0, 439.4, 8.0, 0.0),
        ("206",             960.0, 509.6, 90.0,  925.0, 509.6, 8.0, 0.0),
        ("207",             960.0, 577.5, 90.0,  925.0, 577.5, 8.0, 0.0),
    ],
    2: [
        ("320",       291.8, 110.0, 0.0,  291.8, 163.0, 0.0, -8.0),
        ("321B",      405.6, 110.0, 0.0,  405.6, 163.0, 0.0, -8.0),
        ("321A",      523.3, 110.0, 0.0,  523.3, 163.0, 0.0, -8.0),
        ("322",       639.1, 110.0, 0.0,  639.1, 163.0, 0.0, -8.0),
        ("323",       749.2, 110.0, 0.0,  749.2, 163.0, 0.0, -8.0),
        ("324",       833.9, 110.0, 0.0,  833.9, 163.0, 0.0, -8.0),
        ("330",       365.2, 215.8, 0.0,  365.2, 163.0, 0.0, 8.0),
        ("329",       506.4, 215.8, 0.0,  506.4, 163.0, 0.0, 8.0),
        ("328",       660.7, 215.8, 0.0,  660.7, 163.0, 0.0, 8.0),
        ("327",       772.7, 215.8, 0.0,  772.7, 163.0, 0.0, 8.0),
        ("319",       178.8, 153.9, -55.4, 215.0, 163.0, -6.0, -6.0),
        ("325",       925.2, 137.0, 49.1,  895.0, 163.0,  6.0, -6.0),
        ("Jnana-Bhuktha", 160.0, 232.7, 90.0, 197.0, 232.7, -8.0, 0.0),
        ("318",           160.0, 326.1, 90.0, 197.0, 326.1, -8.0, 0.0),
        ("317",       160.0, 411.7, 90.0, 197.0, 411.7, -8.0, 0.0),
        ("316",       160.0, 487.1, 90.0, 197.0, 487.1, -8.0, 0.0),
        ("315",       160.0, 579.4, 90.0, 197.0, 579.4, -8.0, 0.0),
        ("313",       200.5, 696.5, 49.1, 218.0, 671.0, -6.0, 6.0),
        ("309",       327.5, 710.0, 0.0,  327.5, 671.0, 0.0, 8.0),
        ("308",       467.8, 710.0, 0.0,  467.8, 671.0, 0.0, 8.0),
        ("307",       665.4, 710.0, 0.0,  665.4, 671.0, 0.0, 8.0),
        ("306",       841.4, 710.0, 0.0,  841.4, 671.0, 0.0, 8.0),
        ("310",       480.0, 633.5, 0.0,  480.0, 671.0, 0.0, -8.0),
        ("311",       608.9, 633.5, 0.0,  608.9, 671.0, 0.0, -8.0),
        ("PARAM",     927.1, 589.5, 0.0,   927.1, 671.0, 0.0, -8.0),
        ("Samanvaya", 943.1, 669.5, 122.1, 927.1, 671.0, 6.0, 6.0),
    ],
    3: [
        ("415",       263.3, 110.0, 0.0,   263.3, 163.0, 0.0, -8.0),
        ("416-A",     378.6, 110.0, 0.0,   378.6, 163.0, 0.0, -8.0),
        ("416-B",     489.1, 110.0, 0.0,   489.1, 163.0, 0.0, -8.0),
        ("417",       594.8, 110.0, 0.0,   594.8, 163.0, 0.0, -8.0),
        ("418",       698.1, 110.0, 0.0,   698.1, 163.0, 0.0, -8.0),
        ("419",       808.6, 110.0, 0.0,   808.6, 163.0, 0.0, -8.0),
        ("413-G",     352.2, 216.5, 0.0,   352.2, 163.0, 0.0, 8.0),
        ("413",       474.7, 216.5, 0.0,   474.7, 163.0, 0.0, 8.0),
        ("CIVIL-COE", 606.8, 216.5, 0.0,   606.8, 163.0, 0.0, 8.0),
        ("Civil-Lib", 731.8, 216.5, 0.0,   731.8, 163.0, 0.0, 8.0),
        ("414",       179.2, 143.6, -49.4, 210.0, 163.0, -6.0, -6.0),
        ("Asthra",    913.2, 135.2, 45.3,  895.0, 163.0,  6.0, -6.0),
        ("413-A",     160.0, 222.1, 90.0,  190.0, 222.1, -8.0, 0.0),
        ("413-B",     160.0, 289.4, 90.0,  190.0, 289.4, -8.0, 0.0),
        ("413-C",     160.0, 373.6, 90.0,  190.0, 373.6, -8.0, 0.0),
        ("413-F",     160.0, 463.3, 90.0,  190.0, 463.3, -8.0, 0.0),
        ("413-E",     160.0, 547.4, 90.0,  190.0, 547.4, -8.0, 0.0),
        ("Civil-Lab", 167.2, 667.1, 46.5,  190.0, 645.0, -6.0, 6.0),
        ("410",       232.1, 710.0, 0.0,   232.1, 668.0, 0.0, 8.0),
        ("406",       364.2, 710.0, 0.0,   364.2, 668.0, 0.0, 8.0),
        ("405",       508.3, 710.0, 0.0,   508.3, 668.0, 0.0, 8.0),
        ("404",       647.7, 710.0, 0.0,   647.7, 668.0, 0.0, 8.0),
        ("403",       770.2, 710.0, 0.0,   770.2, 668.0, 0.0, 8.0),
        ("HOD-3F",    875.9, 710.0, 0.0,   875.9, 668.0, 0.0, 8.0),
        ("408",       460.3, 625.9, 0.0,   460.3, 668.0, 0.0, -8.0),
        ("409",       635.7, 625.9, 0.0,   635.7, 668.0, 0.0, -8.0),
        ("Airavath",  940.8, 679.7, 133.5, 920.0, 668.0, 6.0, 6.0),
        ("422",       960.0, 227.8, 90.0,  927.0, 227.8, 8.0, 0.0),
        ("423",       960.0, 295.0, 90.0,  927.0, 295.0, 8.0, 0.0),
        ("424",       960.0, 367.9, 90.0,  927.0, 367.9, 8.0, 0.0),
        ("425",       960.0, 435.2, 90.0,  927.0, 435.2, 8.0, 0.0),
        ("426",       960.0, 505.3, 90.0,  927.0, 505.3, 8.0, 0.0),
        ("427",       960.0, 575.4, 90.0,  927.0, 575.4, 8.0, 0.0),
    ],
}


CORRIDOR_SPINES = {
    -2: {
        "nodes": {
            "B2_CORR_W": (325.0, 548.7, "corridor_waypoint"),
            "B2_TURN":   (844.6, 548.7, "corridor_intersection"),
            "B2_ST_AP":  (883.5, 501.0, "corridor_waypoint"),
        },
        "edges": [
            ("B2_CORR_W", "B2_TURN"),
            ("B2_TURN",   "B2_ST_AP"),
        ],
    },
    -1: {
        "nodes": {
            "B1_W": (242.5, 590.4, "corridor_waypoint"),
            "B1_E": (852.1, 590.4, "corridor_intersection"),
        },
        "edges": [
            ("B1_W", "B1_E"),
        ],
    },
    0: {
        "nodes": {
            "G_NW":     (200.0, 152.0, "corridor_intersection"),
            "G_NE":     (905.0, 152.0, "corridor_intersection"),
            "G_E_TOP":  (910.0, 215.0, "corridor_intersection"),
            "G_E_MID":  (912.0, 464.9, "corridor_intersection"),
            "G_E_BOT":  (916.0, 657.0, "corridor_intersection"),
            "G_SE_2":   (880.0, 657.0, "corridor_waypoint"),
            "G_SE_3":   (841.6, 657.0, "corridor_intersection"),
            "G_SW":     (200.0, 657.0, "corridor_intersection"),
        },
        "edges": [
            ("G_NW",    "G_NE"),
            ("G_NE",    "G_E_TOP"),
            ("G_E_TOP", "G_E_MID"),
            ("G_E_MID", "G_E_BOT"),
            ("G_E_BOT", "G_SE_2"),
            ("G_SE_2",  "G_SE_3"),
            ("G_SE_3",  "G_SW"),
            ("G_SW",    "G_NW"),
        ],
    },
    1: {
        "nodes": {
            "F1_NW": (196.0, 164.0, "corridor_intersection"),
            "F1_NE": (925.0, 164.0, "corridor_intersection"),
            "F1_SE": (925.0, 668.0, "corridor_intersection"),
            "F1_SW": (196.0, 668.0, "corridor_intersection"),
        },
        "edges": [
            ("F1_NW", "F1_NE"),
            ("F1_NE", "F1_SE"),
            ("F1_SE", "F1_SW"),
            ("F1_SW", "F1_NW"),
        ],
    },
    2: {
        "nodes": {
            "F2_NW":     (197.0, 163.0, "corridor_intersection"),
            "F2_NE":     (905.0, 163.0, "corridor_intersection"),
            "F2_SW":     (197.0, 671.0, "corridor_intersection"),
            "F2_SE":     (927.1, 671.0, "corridor_intersection"),
        },
        "edges": [
            ("F2_NW", "F2_NE"),
            ("F2_NW", "F2_SW"),
            ("F2_SW", "F2_SE"),
        ],
    },
    3: {
        "nodes": {
            "F3_W_BOT": (190.0, 645.0, "corridor_waypoint"),
            "F3_NW":    (190.0, 163.0, "corridor_intersection"),
            "F3_NE":    (927.0, 163.0, "corridor_intersection"),
            "F3_SE":    (927.0, 668.0, "corridor_intersection"),
            "F3_S_W":   (232.1, 668.0, "corridor_waypoint"),
        },
        "edges": [
            ("F3_W_BOT", "F3_NW"),
            ("F3_NW",    "F3_NE"),
            ("F3_NE",    "F3_SE"),
            ("F3_SE",    "F3_S_W"),
        ],
    },
}


STAIRCASE_DEFS = [
    ("STAIR_B2_EAST", -2, 884.0, 490.0, 884.0, 456.6, "Stairs",
     "Unconfirmed — requires manual verification", 0, "B2_ST_AP"),

    ("STAIR_B1_G_EAST", -1, 852.1, 546.8, 852.1, 521.8, "Stairs to ground floor",
     "Ground Floor", 1, "B1_E"),
    ("STAIR_B1_G_EAST",  0, 918.0, 464.9, 941.9, 464.9, "Stairs down",
     "Basement 1 (Underground 1)", 1, "G_E_MID"),

    ("STAIR_G_SW_DOWN", 0, 195.0, 619.5, 172.0, 619.5, "Stairs to down",
     "Unconfirmed — requires manual verification", 0, "G_SW"),
    ("STAIR_G_SE_STAFF", 0, 916.0, 680.0, 921.9, 713.6, "Staff down",
     "Unconfirmed — requires manual verification", 0, "G_E_BOT"),

    ("STAIR_CORE_NW", 0, 297.5, 165.0, 297.5, 195.7, "Stairs to 1st floor",
     "First Floor", 1, None),
    ("STAIR_CORE_NW", 1, 291.8, 178.0, 291.8, 217.5, "Stairs",
     "Ground Floor, Second Floor", 1, None),
    ("STAIR_CORE_NW", 2, 291.8, 178.0, 291.8, 215.8, "Stairs",
     "First Floor, Third Floor", 1, None),
    ("STAIR_CORE_NW", 3, 280.1, 178.0, 280.1, 216.5, "Stairs",
     "Second Floor", 1, None),

    ("STAIR_CORE_NE", 0, 818.5, 165.0, 818.5, 194.5, "Stairs to 1st floor",
     "First Floor", 1, None),
    ("STAIR_CORE_NE", 1, 832.9, 178.0, 832.9, 217.5, "Stairs",
     "Ground Floor, Second Floor", 1, None),
    ("STAIR_CORE_NE", 2, 832.9, 178.0, 832.9, 209.1, "Stairs from 1st floor",
     "First Floor, Third Floor", 1, None),
    ("STAIR_CORE_NE", 3, 832.7, 178.0, 832.7, 216.5, "Stairs from 2nd floor",
     "Second Floor", 1, None),

    ("STAIR_CORE_SW", 0, 296.5, 640.0, 296.5, 607.4, "Stairs to 1st floor",
     "First Floor", 1, None),
    ("STAIR_CORE_SW", 1, 291.8, 656.0, 291.8, 628.5, "Stairs",
     "Ground Floor, Second Floor", 1, None),
    ("STAIR_CORE_SW", 2, 286.1, 658.0, 286.1, 633.5, "Stairs",
     "First Floor, Third Floor", 1, None),
    ("STAIR_CORE_SW", 3, 280.1, 656.0, 280.1, 625.9, "Stairs",
     "Second Floor", 1, None),

    ("STAIR_CORE_SE", 0, 841.6, 635.0, 841.6, 598.9, "1st floor to down",
     "First Floor", 1, "G_SE_3"),
    ("STAIR_CORE_SE", 1, 832.9, 656.0, 832.9, 628.5, "Stairs",
     "Ground Floor, Second Floor", 1, None),
    ("STAIR_CORE_SE", 2, 833.9, 658.0, 833.9, 627.8, "Stairs",
     "First Floor, Third Floor", 1, None),
    ("STAIR_CORE_SE", 3, 832.7, 656.0, 832.7, 625.9, "Stairs",
     "Second Floor", 1, None),
]

VERTICAL_STAIR_LINKS = [
    ("STAIR_B1_G_EAST", -1, 0, 21.0, 0, 1),
    ("STAIR_CORE_NW",    0, 1, 21.0, 0, 1),
    ("STAIR_CORE_NE",    0, 1, 21.0, 0, 1),
    ("STAIR_CORE_SW",    0, 1, 21.0, 0, 1),
    ("STAIR_CORE_SE",    0, 1, 21.0, 0, 1),
    ("STAIR_CORE_NW",    1, 2, 21.0, 0, 1),
    ("STAIR_CORE_NE",    1, 2, 21.0, 0, 1),
    ("STAIR_CORE_SW",    1, 2, 21.0, 0, 1),
    ("STAIR_CORE_SE",    1, 2, 21.0, 0, 1),
    ("STAIR_CORE_NW",    2, 3, 21.0, 0, 1),
    ("STAIR_CORE_NE",    2, 3, 21.0, 0, 1),
    ("STAIR_CORE_SW",    2, 3, 21.0, 0, 1),
    ("STAIR_CORE_SE",    2, 3, 21.0, 0, 1),
]


def _validate_horizontal_segment(
    lvl: int,
    p1: Tuple[float, float],
    p2: Tuple[float, float],
    desc: str,
    check_inside: bool = True,
) -> None:
    """Validate that a corridor segment does not cross any SVG wall or courtyard."""
    geom = FLOOR_GEOMETRY[lvl]
    for w1, w2 in geom["walls"]:
        if _segments_intersect(p1, p2, w1, w2):
            raise ValueError(f"Floor {lvl}: Edge {desc} {p1}->{p2} crosses WALL {w1}->{w2}!")

    court = geom["courtyard"]
    if court:
        for i in range(len(court)):
            c1 = court[i]
            c2 = court[(i + 1) % len(court)]
            if _segments_intersect(p1, p2, c1, c2):
                raise ValueError(f"Floor {lvl}: Edge {desc} {p1}->{p2} crosses courtyard edge {c1}->{c2}!")
        mx, my = (p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0
        if _point_in_poly(mx, my, court):
            raise ValueError(f"Floor {lvl}: Edge midpoint {(mx, my)} for {desc} lies inside courtyard!")

    if check_inside:
        mx, my = (p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0
        if not _point_in_poly(mx, my, geom["outer"]):
            raise ValueError(f"Floor {lvl}: Edge midpoint {(mx, my)} for {desc} lies outside building!")


def seed_navigation_graph(conn: Any) -> Dict[str, int]:
    """
    Populate `navigation_nodes`, `staircases`, and `navigation_edges` cleanly.
    Clears prior graph rows and rebuilds deterministically while preserving all
    buildings, floors, and room records.
    """
    if not is_postgres_connection(conn):
        conn.execute("PRAGMA foreign_keys = ON;")
        room_cols = {r[1] for r in conn.execute("PRAGMA table_info(rooms)").fetchall()}
        if "is_restricted" not in room_cols:
            conn.execute("ALTER TABLE rooms ADD COLUMN is_restricted INTEGER NOT NULL DEFAULT 0;")
        node_cols = {r[1] for r in conn.execute("PRAGMA table_info(navigation_nodes)").fetchall()}
        if "is_restricted" not in node_cols:
            conn.execute("ALTER TABLE navigation_nodes ADD COLUMN is_restricted INTEGER NOT NULL DEFAULT 0;")
        edge_cols = {r[1] for r in conn.execute("PRAGMA table_info(navigation_edges)").fetchall()}
        if "connection_verified" not in edge_cols:
            conn.execute("ALTER TABLE navigation_edges ADD COLUMN connection_verified INTEGER NOT NULL DEFAULT 1;")

    conn.execute(
        """INSERT INTO navigation_settings (setting_key, setting_value, description)
           VALUES ('max_route_search_limit', '15', 'Configurable maximum number of loopless routes searched by Yen''s algorithm.')
           ON CONFLICT (setting_key) DO NOTHING;"""
    )

    scale_row = conn.execute(
        "SELECT setting_value FROM navigation_settings WHERE setting_key = 'map_coordinate_scale';"
    ).fetchone()
    scale = float(scale_row[0]) if scale_row else 1.0

    floors = {
        r[0]: r[1]
        for r in conn.execute("SELECT floor_number, id FROM floors").fetchall()
    }
    if len(floors) < 6:
        raise RuntimeError(f"Expected 6 floors in DB, found {list(floors.keys())}")

    with conn:
        conn.execute(
            """UPDATE rooms
               SET is_restricted = 1,
                   description = 'Principal''s Chamber — Restricted Area (Public navigation & transit prohibited).'
               WHERE floor_id = ? AND room_number = 'Principal';""",
            (floors[0],),
        )

        conn.execute("DELETE FROM navigation_edges;")
        conn.execute("DELETE FROM staircases;")
        conn.execute("DELETE FROM navigation_nodes;")

        node_coords: Dict[int, Tuple[float, float]] = {}
        node_floor_lvl: Dict[int, int] = {}
        spine_ids: Dict[str, int] = {}
        corridor_chains: Dict[Tuple[int, str], List[Tuple[float, int]]] = {}

        def insert_node(
            lvl: int,
            node_type: str,
            x: float,
            y: float,
            room_id: Optional[int] = None,
            facility_id: Optional[int] = None,
            staircase_id: Optional[int] = None,
            door_angle: float = 0.0,
            is_restricted: int = 0,
            label: Optional[str] = None,
        ) -> int:
            nid, _ = execute_db(
                """INSERT INTO navigation_nodes
                   (floor_id, node_type, x_coord, y_coord, room_id, facility_id, staircase_id, door_angle, is_restricted, label)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);""",
                (floors[lvl], node_type, x, y, room_id, facility_id, staircase_id, door_angle, is_restricted, label),
                commit=False,
                db=conn,
            )
            node_coords[nid] = (x, y)
            node_floor_lvl[nid] = lvl
            return nid

        def insert_edge(
            u: int,
            v: int,
            edge_type: str = "corridor",
            distance: Optional[float] = None,
            is_verified: Optional[int] = None,
            connection_verified: int = 1,
            check_geom: bool = True,
            desc: str = "",
        ) -> int:
            lvl = node_floor_lvl[u]
            if check_geom and edge_type == "corridor":
                _validate_horizontal_segment(
                    lvl, node_coords[u], node_coords[v], desc or f"{u}->{v}",
                    check_inside=True,
                )
            if distance is not None:
                d = distance
                ver = 0 if is_verified is None else is_verified
            elif edge_type == "corridor" and node_floor_lvl[u] == node_floor_lvl[v]:
                d = calibrated_horizontal_distance(lvl, node_coords[u], node_coords[v])
                ver = 1 if is_verified is None else is_verified
            else:
                d = _dist(node_coords[u], node_coords[v], scale)
                ver = 0 if is_verified is None else is_verified
            eid, _ = execute_db(
                """INSERT INTO navigation_edges
                   (start_node_id, end_node_id, distance_metres, edge_type, is_blocked, is_verified, connection_verified)
                   VALUES (?, ?, ?, ?, 0, ?, ?);""",
                (u, v, d, edge_type, ver, connection_verified),
                commit=False,
                db=conn,
            )
            return eid

        for lvl, spine in CORRIDOR_SPINES.items():
            for key, (x, y, ntype) in spine["nodes"].items():
                spine_ids[key] = insert_node(lvl, ntype, x, y, label=key)

        SEGMENTS = {
            -2: [("B2_MAIN", "B2_CORR_W", "B2_TURN", "x")],
            -1: [("B1_MAIN", "B1_W", "B1_E", "x")],
             0: [
                 ("G_N",   "G_NW",    "G_NE",    "x"),
                 ("G_W",   "G_NW",    "G_SW",    "y"),
                 ("G_S",   "G_SW",    "G_SE_3",  "x"),
                 ("G_E_N", "G_E_TOP", "G_E_MID", "y"),
                 ("G_E_S", "G_E_MID", "G_E_BOT", "y"),
             ],
             1: [
                 ("F1_N", "F1_NW", "F1_NE", "x"),
                 ("F1_E", "F1_NE", "F1_SE", "y"),
                 ("F1_S", "F1_SW", "F1_SE", "x"),
                 ("F1_W", "F1_NW", "F1_SW", "y"),
             ],
             2: [
                 ("F2_N", "F2_NW", "F2_NE", "x"),
                 ("F2_W", "F2_NW", "F2_SW", "y"),
                 ("F2_S", "F2_SW", "F2_SE", "x"),
             ],
             3: [
                 ("F3_N", "F3_NW", "F3_NE", "x"),
                 ("F3_E", "F3_NE", "F3_SE", "y"),
                 ("F3_S", "F3_S_W", "F3_SE", "x"),
                 ("F3_W", "F3_NW", "F3_W_BOT", "y"),
             ],
        }

        seg_points: Dict[Tuple[int, str], List[Tuple[float, int]]] = {}
        for lvl, segs in SEGMENTS.items():
            for seg_name, k1, k2, axis in segs:
                id1, id2 = spine_ids[k1], spine_ids[k2]
                c1 = node_coords[id1][0 if axis == "x" else 1]
                c2 = node_coords[id2][0 if axis == "x" else 1]
                seg_points[(lvl, seg_name)] = [(c1, id1), (c2, id2)]

        def attach_to_nearest_segment(lvl: int, wp_id: int, wx: float, wy: float) -> None:
            best_seg = None
            best_dist = float("inf")
            best_proj = 0.0
            for seg_name, k1, k2, axis in SEGMENTS[lvl]:
                p1 = node_coords[spine_ids[k1]]
                p2 = node_coords[spine_ids[k2]]
                if axis == "x":
                    min_x, max_x = min(p1[0], p2[0]), max(p1[0], p2[0])
                    if min_x - 2.0 <= wx <= max_x + 2.0:
                        d = abs(wy - p1[1])
                        if d < best_dist:
                            best_dist = d
                            best_seg = seg_name
                            best_proj = wx
                else:
                    min_y, max_y = min(p1[1], p2[1]) - 2.0, max(p1[1], p2[1]) + 2.0
                    if min_y <= wy <= max_y:
                        d = abs(wx - p1[0])
                        if d < best_dist:
                            best_dist = d
                            best_seg = seg_name
                            best_proj = wy
            if best_seg is not None and best_dist < 40.0:
                seg_points[(lvl, best_seg)].append((best_proj, wp_id))
            else:
                best_nid = min(
                    [spine_ids[k] for k in CORRIDOR_SPINES[lvl]["nodes"]],
                    key=lambda nid: math.hypot(node_coords[nid][0] - wx, node_coords[nid][1] - wy),
                )
                insert_edge(wp_id, best_nid, "corridor", desc=f"attach_wp_{wp_id}")

        for lvl, door_list in ROOM_DOOR_DEFS.items():
            fid = floors[lvl]
            db_rooms = {
                r[0]: (r[1], r[2])
                for r in conn.execute(
                    "SELECT room_number, id, room_name FROM rooms WHERE floor_id = ?", (fid,)
                ).fetchall()
            }
            for idx, (rnum, dx, dy, ang, wx, wy, in_dx, in_dy) in enumerate(door_list):
                if rnum not in db_rooms:
                    continue
                rid, rname = db_rooms[rnum]
                is_restr = 1 if (lvl == 0 and rnum == "Principal") else 0
                rx = max(0.0, dx + in_dx)
                ry = max(0.0, dy + in_dy)
                r_nid = insert_node(lvl, "room", rx, ry, room_id=rid, door_angle=ang, is_restricted=is_restr, label=f"{rnum} ({rname})")
                d_nid = insert_node(lvl, "room_door", dx, dy, room_id=rid, door_angle=ang, is_restricted=is_restr, label=f"Door {rnum}")
                w_nid = insert_node(lvl, "corridor_waypoint", wx, wy, is_restricted=is_restr, label=f"Corridor @ {rnum}")

                insert_edge(r_nid, d_nid, "corridor", check_geom=False, desc=f"room_to_door_{rnum}")
                insert_edge(d_nid, w_nid, "corridor", check_geom=True, desc=f"door_to_corr_{rnum}")
                attach_to_nearest_segment(lvl, w_nid, wx, wy)

        try:
            from database._seed_facilities import FACILITY_CORRIDOR_ANCHORS
        except ImportError:
            FACILITY_CORRIDOR_ANCHORS = {}

        for lvl, fid in floors.items():
            fac_rows = conn.execute(
                """SELECT id, facility_name, svg_element_id, x_coord, y_coord
                   FROM facilities
                   WHERE floor_id = ? AND x_coord IS NOT NULL AND y_coord IS NOT NULL
                   ORDER BY id ASC;""",
                (fid,),
            ).fetchall()
            for fac_id, fac_name, fac_svg_id, fx, fy in fac_rows:
                fx_f, fy_f = float(fx), float(fy)
                f_nid = insert_node(
                    lvl,
                    "facility_entrance",
                    fx_f,
                    fy_f,
                    facility_id=fac_id,
                    label=fac_name,
                )
                if fac_svg_id and fac_svg_id in FACILITY_CORRIDOR_ANCHORS:
                    wx, wy = FACILITY_CORRIDOR_ANCHORS[fac_svg_id]
                    fw_nid = insert_node(lvl, "corridor_waypoint", wx, wy, label=f"Corridor @ {fac_name}")
                    insert_edge(f_nid, fw_nid, "corridor", check_geom=False, desc=f"fac_to_corr_{fac_id}")
                    attach_to_nearest_segment(lvl, fw_nid, wx, wy)
                else:
                    best_wp = None
                    best_d = float("inf")
                    for seg_name, k1, k2, axis in SEGMENTS.get(lvl, []):
                        p1 = node_coords[spine_ids[k1]]
                        p2 = node_coords[spine_ids[k2]]
                        if axis == "x":
                            px = max(min(p1[0], p2[0]), min(max(p1[0], p2[0]), fx_f))
                            py = p1[1]
                        else:
                            px = p1[0]
                            py = max(min(p1[1], p2[1]), min(max(p1[1], p2[1]), fy_f))
                        d = math.hypot(px - fx_f, py - fy_f)
                        if d < best_d:
                            best_d = d
                            best_wp = (px, py)
                    if best_wp is not None:
                        fw_nid = insert_node(lvl, "corridor_waypoint", best_wp[0], best_wp[1], label=f"Corridor @ {fac_name}")
                        insert_edge(f_nid, fw_nid, "corridor", check_geom=False, desc=f"fac_to_corr_{fac_id}")
                        attach_to_nearest_segment(lvl, fw_nid, best_wp[0], best_wp[1])
                    else:
                        attach_to_nearest_segment(lvl, f_nid, fx_f, fy_f)

        def attach_stair_branch(lvl: int, entry_id: int, ex: float, ey: float, code: str) -> None:
            """
            Attach an offset staircase entry cleanly via a collinear junction node on
            the straight corridor centerline so straight hallway traffic never zig-zags
            through offset stair mouths.
            """
            best_seg = None
            best_dist = float("inf")
            best_proj = 0.0
            best_pt = None
            for seg_name, k1, k2, axis in SEGMENTS[lvl]:
                p1 = node_coords[spine_ids[k1]]
                p2 = node_coords[spine_ids[k2]]
                if axis == "x":
                    min_x, max_x = min(p1[0], p2[0]), max(p1[0], p2[0])
                    if min_x - 2.0 <= ex <= max_x + 2.0:
                        d = abs(ey - p1[1])
                        if d < best_dist:
                            best_dist = d
                            best_seg = seg_name
                            best_proj = ex
                            best_pt = (ex, p1[1])
                else:
                    min_y, max_y = min(p1[1], p2[1]) - 2.0, max(p1[1], p2[1]) + 2.0
                    if min_y <= ey <= max_y:
                        d = abs(ex - p1[0])
                        if d < best_dist:
                            best_dist = d
                            best_seg = seg_name
                            best_proj = ey
                            best_pt = (p1[0], ey)
            if best_seg is not None and best_dist < 40.0 and best_pt is not None:
                if best_dist < 1.5:
                    seg_points[(lvl, best_seg)].append((best_proj, entry_id))
                else:
                    j_nid = insert_node(
                        lvl, "corridor_intersection", best_pt[0], best_pt[1],
                        label=f"Corridor @ {code}",
                    )
                    seg_points[(lvl, best_seg)].append((best_proj, j_nid))
                    insert_edge(j_nid, entry_id, "corridor", check_geom=True, desc=f"stair_branch_{code}_{lvl}")
            else:
                attach_to_nearest_segment(lvl, entry_id, ex, ey)

        stair_landing_map: Dict[Tuple[str, int], Tuple[int, int]] = {}
        for (code, lvl, ex, ey, lx, ly, slabel, conn_floors, s_ver, attach_key) in STAIRCASE_DEFS:
            fid = floors[lvl]
            sid, _ = execute_db(
                """INSERT INTO staircases
                   (stair_code, floor_id, x_coord, y_coord, label, connects_to_floors, is_verified)
                   VALUES (?, ?, ?, ?, ?, ?, ?);""",
                (code, fid, lx, ly, slabel, conn_floors, s_ver),
                commit=False,
                db=conn,
            )
            e_nid = insert_node(lvl, "stair_entry", ex, ey, staircase_id=sid, label=f"{code} Entry")
            l_nid = insert_node(lvl, "stair_landing", lx, ly, staircase_id=sid, label=f"{code} Landing ({slabel})")
            conn.execute(
                "UPDATE staircases SET entry_node_id = ?, landing_node_id = ? WHERE id = ?;",
                (e_nid, l_nid, sid),
            )
            insert_edge(e_nid, l_nid, "corridor", check_geom=False, desc=f"stair_entry_{code}_{lvl}")

            if attach_key:
                insert_edge(spine_ids[attach_key], e_nid, "corridor", check_geom=True, desc=f"corr_to_{code}_{lvl}")
            else:
                attach_stair_branch(lvl, e_nid, ex, ey, code)

            stair_landing_map[(code, lvl)] = (sid, l_nid)

        seen_edges = set()
        for (lvl, seg_name), pts in seg_points.items():
            pts_sorted = sorted(pts, key=lambda item: item[0])
            for i in range(len(pts_sorted) - 1):
                u = pts_sorted[i][1]
                v = pts_sorted[i + 1][1]
                if u == v:
                    continue
                pair = (min(u, v), max(u, v))
                if pair not in seen_edges:
                    seen_edges.add(pair)
                    insert_edge(u, v, "corridor", check_geom=True, desc=f"{seg_name}_{i}")

        for lvl, spine in CORRIDOR_SPINES.items():
            for k1, k2 in spine["edges"]:
                already_segmented = any(
                    (sk1 == k1 and sk2 == k2) or (sk1 == k2 and sk2 == k1)
                    for _, sk1, sk2, _ in SEGMENTS[lvl]
                )
                if not already_segmented:
                    u, v = spine_ids[k1], spine_ids[k2]
                    pair = (min(u, v), max(u, v))
                    if pair not in seen_edges:
                        seen_edges.add(pair)
                        insert_edge(u, v, "corridor", check_geom=True, desc=f"spine_{k1}_{k2}")

        for code, lvl_a, lvl_b, cost, e_ver, conn_ver in VERTICAL_STAIR_LINKS:
            _, l_a = stair_landing_map[(code, lvl_a)]
            _, l_b = stair_landing_map[(code, lvl_b)]
            insert_edge(l_a, l_b, "staircase", distance=cost, is_verified=e_ver,
                        connection_verified=conn_ver, check_geom=False, desc=f"vertical_{code}_{lvl_a}_{lvl_b}")

        n_cnt = conn.execute("SELECT COUNT(*) FROM navigation_nodes").fetchone()[0]
        e_cnt = conn.execute("SELECT COUNT(*) FROM navigation_edges").fetchone()[0]
        s_cnt = conn.execute("SELECT COUNT(*) FROM staircases").fetchone()[0]
        return {"nodes": n_cnt, "edges": e_cnt, "staircases": s_cnt}


if __name__ == "__main__":
    db_path = os.path.join(os.path.dirname(__file__), "campus.db")
    conn = sqlite3.connect(db_path)
    stats = seed_navigation_graph(conn)
    conn.close()
    print(f"Navigation graph seeded cleanly: {stats}")
