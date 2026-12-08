"""
navigation/calibration.py — Physical Floor-Map Coordinate Calibration
=====================================================================
Converts 2D SVG floor-plan coordinates into physical distances (metres) using
verified building corridor reference spans:

    - Longer horizontal corridor (left-to-right, X-axis): 40.0 m
    - Shorter vertical corridor  (top-to-bottom, Y-axis): 30.0 m

Each full-loop floor (Ground, First, Second, Third) is calibrated individually
from its exact inner corridor corner-to-corner SVG spans using anisotropic
per-axis scaling (scale_x != scale_y by ~8% across the floor blueprints).
Basement 1 and Basement 2 share the exact same 800.0 SVG-unit building width
as Ground Floor and inherit the verified Ground Floor corridor scales.

Staircase flights remain marked uncalibrated (`is_verified = 0`) until physical
staircase travel distances are measured; unverified staircase weights are NEVER
silently added into user-facing metre totals.
"""

from dataclasses import dataclass
import math
import sqlite3
from typing import Dict, Tuple


HORIZONTAL_CORRIDOR_METRES = 40.0
VERTICAL_CORRIDOR_METRES = 30.0

UNVERIFIED_STAIR_ROUTING_PENALTY_M = 21.0


@dataclass(frozen=True)
class FloorCalibration:
    """Verified per-axis SVG-to-metre calibration metadata for a single floor."""
    floor_number: int
    floor_label: str
    x_ref_start: str
    x_ref_end: str
    x_span_svg: float
    y_ref_start: str
    y_ref_end: str
    y_span_svg: float
    x_physical_metres: float = HORIZONTAL_CORRIDOR_METRES
    y_physical_metres: float = VERTICAL_CORRIDOR_METRES
    inherited_from_ground: bool = False

    @property
    def scale_x(self) -> float:
        """Metres per SVG unit along the horizontal (X) axis."""
        return self.x_physical_metres / self.x_span_svg

    @property
    def scale_y(self) -> float:
        """Metres per SVG unit along the vertical (Y) axis."""
        return self.y_physical_metres / self.y_span_svg


FLOOR_CALIBRATION: Dict[int, FloorCalibration] = {
    -2: FloorCalibration(
        floor_number=-2,
        floor_label="Basement 2",
        x_ref_start="G_NW (200.0, 152.0) [inherited 800-unit building scale]",
        x_ref_end="G_SE_1 (928.0, 665.0)",
        x_span_svg=728.0,
        y_ref_start="G_NW (200.0, 152.0)",
        y_ref_end="G_SW (200.0, 657.0)",
        y_span_svg=505.0,
        inherited_from_ground=True,
    ),
    -1: FloorCalibration(
        floor_number=-1,
        floor_label="Basement 1",
        x_ref_start="G_NW (200.0, 152.0) [inherited 800-unit building scale]",
        x_ref_end="G_SE_1 (928.0, 665.0)",
        x_span_svg=728.0,
        y_ref_start="G_NW (200.0, 152.0)",
        y_ref_end="G_SW (200.0, 657.0)",
        y_span_svg=505.0,
        inherited_from_ground=True,
    ),
    0: FloorCalibration(
        floor_number=0,
        floor_label="Ground Floor",
        x_ref_start="G_NW (200.0, 152.0)",
        x_ref_end="G_SE_1 (928.0, 665.0)",
        x_span_svg=728.0,
        y_ref_start="G_NW (200.0, 152.0)",
        y_ref_end="G_SW (200.0, 657.0)",
        y_span_svg=505.0,
    ),
    1: FloorCalibration(
        floor_number=1,
        floor_label="First Floor",
        x_ref_start="F1_NW (196.0, 164.0)",
        x_ref_end="F1_NE (925.0, 164.0)",
        x_span_svg=729.0,
        y_ref_start="F1_NW (196.0, 164.0)",
        y_ref_end="F1_SW (196.0, 668.0)",
        y_span_svg=504.0,
    ),
    2: FloorCalibration(
        floor_number=2,
        floor_label="Second Floor",
        x_ref_start="F2_NW (197.0, 163.0)",
        x_ref_end="F2_SE (927.1, 671.0)",
        x_span_svg=730.1,
        y_ref_start="F2_NW (197.0, 163.0)",
        y_ref_end="F2_SW (197.0, 671.0)",
        y_span_svg=508.0,
    ),
    3: FloorCalibration(
        floor_number=3,
        floor_label="Third Floor",
        x_ref_start="F3_NW (190.0, 163.0)",
        x_ref_end="F3_NE (927.0, 163.0)",
        x_span_svg=737.0,
        y_ref_start="F3_NW (190.0, 163.0)",
        y_ref_end="F3_SE (927.0, 668.0)",
        y_span_svg=505.0,
    ),
}


def get_floor_calibration(floor_number: int) -> FloorCalibration:
    """Return calibration parameters for `floor_number` (defaulting to Ground Floor)."""
    return FLOOR_CALIBRATION.get(floor_number, FLOOR_CALIBRATION[0])


def calibrated_horizontal_distance(
    floor_number: int,
    p1: Tuple[float, float],
    p2: Tuple[float, float],
) -> float:
    """
    Compute physical Euclidean walking distance in metres between SVG points
    p1=(x1, y1) and p2=(x2, y2) on `floor_number` using per-axis calibration:

        dx_m = (x2 - x1) * scale_x
        dy_m = (y2 - y1) * scale_y
        dist_m = sqrt(dx_m^2 + dy_m^2)
    """
    cal = get_floor_calibration(floor_number)
    dx_m = (p2[0] - p1[0]) * cal.scale_x
    dy_m = (p2[1] - p1[1]) * cal.scale_y
    dist_m = math.hypot(dx_m, dy_m)
    return round(max(dist_m, 0.05), 3)


def edge_routing_weight(edge) -> float:
    """
    Return the consistent physical-scale weight used by Dijkstra / Yen's algorithm.
    - Calibrated horizontal & verified stair edges: `edge.distance_metres` (in metres).
    - Unverified staircase edges: consistent nominal penalty in equivalent metres
      (`UNVERIFIED_STAIR_ROUTING_PENALTY_M`) so Dijkstra compares floor transitions
      fairly without silently treating nominal 100 SVG units as 100 metres.
    """
    if edge.edge_type == "staircase" and not edge.is_verified:
        return UNVERIFIED_STAIR_ROUTING_PENALTY_M
    return float(edge.distance_metres)


def calibrate_database_edges(conn: sqlite3.Connection) -> Dict[str, int]:
    """
    Recalculate all horizontal (same-floor, non-staircase) navigation edges in
    SQLite using per-floor anisotropic calibration (40 m horizontal × 30 m vertical)
    and mark them `is_verified = 1`. Staircase edges remain `is_verified = 0`
    (uncalibrated) unless physically verified separately.
    """
    rows = conn.execute(
        """SELECT e.id, e.edge_type, e.is_verified,
                  n1.floor_id AS f1, f1.floor_number AS fl_num1, n1.x_coord AS x1, n1.y_coord AS y1,
                  n2.floor_id AS f2, n2.x_coord AS x2, n2.y_coord AS y2
           FROM navigation_edges e
           JOIN navigation_nodes n1 ON e.start_node_id = n1.id
           JOIN navigation_nodes n2 ON e.end_node_id = n2.id
           JOIN floors f1 ON n1.floor_id = f1.id;"""
    ).fetchall()

    horiz_updated = 0
    stairs_uncalibrated = 0
    with conn:
        for r in rows:
            eid = r[0]
            etype = r[1]
            f1, fl_num1, x1, y1 = r[3], r[4], float(r[5]), float(r[6])
            f2, x2, y2 = r[7], float(r[8]), float(r[9])
            if etype == "staircase" or f1 != f2:
                stairs_uncalibrated += 1
                continue
            dist_m = calibrated_horizontal_distance(fl_num1, (x1, y1), (x2, y2))
            conn.execute(
                "UPDATE navigation_edges SET distance_metres = ?, is_verified = 1 WHERE id = ?;",
                (dist_m, eid),
            )
            horiz_updated += 1

    return {
        "horizontal_edges_calibrated": horiz_updated,
        "staircase_edges_uncalibrated": stairs_uncalibrated,
    }
