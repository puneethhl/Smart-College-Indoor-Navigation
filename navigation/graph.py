"""
navigation/graph.py — Indoor Navigation Graph Loader
=====================================================
Loads verified navigation nodes, walkable edges, restricted room flags, and
staircase records from SQLite into an in-memory adjacency graph for pathfinding.

Public Navigation Filtering:
    - Excludes blocked edges (`is_blocked = 1`).
    - Excludes restricted nodes/chambers (`is_restricted = 1`, e.g., Principal's Chamber).
    - Excludes unverified staircase connections (`connection_verified = 0`).
"""

from dataclasses import dataclass, field
import re
import sqlite3
from typing import Dict, List, Optional, Set, Tuple

from database.db import get_db


def _format_place_label(
    room_number: Optional[str],
    room_name: Optional[str],
    facility_name: Optional[str],
    fallback: Optional[str],
) -> Optional[str]:
    """Build a clean human-readable room/facility display name without raw node codes."""
    if facility_name and str(facility_name).strip():
        return str(facility_name).strip()
    rnum = str(room_number or "").strip()
    rname = str(room_name or "").strip()
    if rnum and rname:
        cleaned_name = re.sub(rf"\s*\({re.escape(rnum)}\)\s*$", "", rname, flags=re.IGNORECASE).strip()
        num_prefix = rnum.split("-")[0]
        if num_prefix.isdigit():
            cleaned_name = re.sub(rf"\s*\({re.escape(num_prefix)}\)\s*$", "", cleaned_name, flags=re.IGNORECASE).strip()
        if not any(ch.isdigit() for ch in rnum):
            return rname
        if cleaned_name.lower() in (rnum.lower(), f"room {rnum.lower()}", f"room {num_prefix.lower()}"):
            return f"Room {rnum}"
        return f"Room {rnum} ({cleaned_name})"
    if rname:
        return rname
    if rnum:
        return f"Room {rnum}" if any(ch.isdigit() for ch in rnum) else rnum
    return fallback


@dataclass(frozen=True)
class NavNode:
    """Represents a single vertex in the indoor campus navigation graph."""
    id: int
    floor_id: int
    floor_number: int
    floor_name: str
    node_type: str
    x_coord: float
    y_coord: float
    room_id: Optional[int] = None
    facility_id: Optional[int] = None
    staircase_id: Optional[int] = None
    door_angle: float = 0.0
    is_restricted: bool = False
    label: Optional[str] = None
    stair_code: Optional[str] = None
    display_label: Optional[str] = None

    def to_dict(self) -> Dict:
        return {
            "id": self.id,
            "floor_id": self.floor_id,
            "floor_number": self.floor_number,
            "floor_name": self.floor_name,
            "node_type": self.node_type,
            "x_coord": self.x_coord,
            "y_coord": self.y_coord,
            "room_id": self.room_id,
            "facility_id": self.facility_id,
            "staircase_id": self.staircase_id,
            "door_angle": self.door_angle,
            "is_restricted": self.is_restricted,
            "label": self.label,
            "stair_code": self.stair_code,
            "display_label": self.display_label or self.label,
        }


@dataclass(frozen=True)
class NavEdge:
    """Represents a walkable edge between two navigation nodes."""
    id: int
    start_node_id: int
    end_node_id: int
    distance_metres: float
    edge_type: str
    is_blocked: bool
    is_verified: bool
    connection_verified: bool = True

    def to_dict(self, from_node: Optional[NavNode] = None, to_node: Optional[NavNode] = None) -> Dict:
        return {
            "id": self.id,
            "start_node_id": from_node.id if from_node else self.start_node_id,
            "end_node_id": to_node.id if to_node else self.end_node_id,
            "from_floor_id": from_node.floor_id if from_node else None,
            "to_floor_id": to_node.floor_id if to_node else None,
            "distance_metres": self.distance_metres,
            "edge_type": self.edge_type,
            "is_blocked": self.is_blocked,
            "is_verified": self.is_verified,
            "connection_verified": self.connection_verified,
        }


@dataclass
class NavigationGraph:
    """In-memory undirected indoor navigation graph loaded from SQLite."""
    nodes: Dict[int, NavNode] = field(default_factory=dict)
    edges: Dict[int, NavEdge] = field(default_factory=dict)
    adjacency: Dict[int, List[Tuple[int, NavEdge]]] = field(default_factory=dict)
    room_to_nodes: Dict[int, List[int]] = field(default_factory=dict)
    facility_to_nodes: Dict[int, List[int]] = field(default_factory=dict)
    staircases: Dict[int, Dict] = field(default_factory=dict)
    restricted_room_ids: Set[int] = field(default_factory=set)
    coordinate_scale: float = 1.0
    walking_speed_mps: float = 1.4
    stair_penalty_seconds: float = 15.0
    max_route_search_limit: int = 15

    def neighbors(
        self,
        node_id: int,
        include_blocked: bool = False,
        include_restricted: bool = False,
        include_unverified_connections: bool = False,
    ) -> List[Tuple[int, NavEdge]]:
        """
        Return adjacent (neighbor_node_id, NavEdge) tuples for public navigation.
        Strictly filters out blocked edges, restricted areas, and unverified staircase links.
        """
        if not include_restricted and self.nodes[node_id].is_restricted:
            return []
        items = self.adjacency.get(node_id, [])
        result: List[Tuple[int, NavEdge]] = []
        for nbr_id, edge in items:
            if not include_blocked and edge.is_blocked:
                continue
            if not include_unverified_connections and not edge.connection_verified:
                continue
            if not include_restricted and self.nodes[nbr_id].is_restricted:
                continue
            result.append((nbr_id, edge))
        return result

    def get_room_entry_nodes(self, room_id: int, include_restricted: bool = False) -> List[int]:
        """
        Return selectable entrance node IDs associated with a room.
        Prefers 'room_door' entrance nodes so routes begin and end at the actual
        room doorway (evaluating all doors for multi-door rooms), falling back
        to 'room' nodes only if no doorway node exists.
        """
        if not include_restricted and room_id in self.restricted_room_ids:
            return []
        candidate_ids = [
            nid for nid in self.room_to_nodes.get(room_id, [])
            if include_restricted or not self.nodes[nid].is_restricted
        ]
        if not candidate_ids:
            return []
        door_nodes = [nid for nid in candidate_ids if self.nodes[nid].node_type == "room_door"]
        if door_nodes:
            return door_nodes
        return candidate_ids

    def get_facility_entry_nodes(self, facility_id: int, include_restricted: bool = False) -> List[int]:
        """Return selectable entrance node IDs associated with a verified facility."""
        return [
            nid for nid in self.facility_to_nodes.get(facility_id, [])
            if include_restricted or not self.nodes[nid].is_restricted
        ]

    def get_endpoint_nodes(
        self,
        room_id: Optional[int] = None,
        facility_id: Optional[int] = None,
        include_restricted: bool = False,
    ) -> List[int]:
        """Unified helper returning entry nodes for either a room or a verified facility."""
        if room_id is not None:
            return self.get_room_entry_nodes(room_id, include_restricted=include_restricted)
        if facility_id is not None:
            return self.get_facility_entry_nodes(facility_id, include_restricted=include_restricted)
        return []


def load_navigation_graph(
    db: Optional[sqlite3.Connection] = None,
    blocked_edge_ids: Optional[Set[int]] = None,
) -> NavigationGraph:
    """
    Construct a NavigationGraph directly from SQLite tables:
    `navigation_nodes`, `navigation_edges`, `rooms`, `floors`, `staircases`, and `navigation_settings`.
    """
    conn = db or get_db()
    extra_blocked = blocked_edge_ids or set()

    settings_map: Dict[str, str] = {}
    for row in conn.execute("SELECT setting_key, setting_value FROM navigation_settings;").fetchall():
        settings_map[row["setting_key"]] = row["setting_value"]

    coord_scale = float(settings_map.get("map_coordinate_scale", "1.0"))
    walk_speed = float(settings_map.get("walking_speed_mps", "1.4"))
    stair_pen = float(settings_map.get("stair_penalty_seconds", "15.0"))
    max_limit = int(settings_map.get("max_route_search_limit", "15"))

    room_cols = {r["name"] for r in conn.execute("PRAGMA table_info(rooms);").fetchall()}
    node_cols = {r["name"] for r in conn.execute("PRAGMA table_info(navigation_nodes);").fetchall()}
    edge_cols = {r["name"] for r in conn.execute("PRAGMA table_info(navigation_edges);").fetchall()}

    restricted_rooms: Set[int] = set()
    if "is_restricted" in room_cols:
        for rr in conn.execute("SELECT id FROM rooms WHERE is_restricted = 1;").fetchall():
            restricted_rooms.add(rr["id"])

    staircases: Dict[int, Dict] = {}
    stair_tbl = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='staircases';"
    ).fetchone()
    if stair_tbl:
        stair_rows = conn.execute(
            """SELECT s.id, s.stair_code, s.floor_id, s.entry_node_id, s.landing_node_id,
                      s.x_coord, s.y_coord, s.label, s.connects_to_floors, s.is_verified,
                      f.floor_number, f.floor_name
               FROM staircases s
               JOIN floors f ON s.floor_id = f.id;"""
        ).fetchall()
        for sr in stair_rows:
            staircases[sr["id"]] = dict(sr)

    fac_tbl = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='facilities';"
    ).fetchone()
    fac_join = "LEFT JOIN facilities fac ON n.facility_id = fac.id" if fac_tbl else ""
    fac_select = "fac.facility_name AS live_facility_name" if fac_tbl else "NULL AS live_facility_name"

    node_restr_expr = "n.is_restricted" if "is_restricted" in node_cols else "0 AS is_restricted"
    node_rows = conn.execute(
        f"""SELECT n.id, n.floor_id, f.floor_number, f.floor_name,
                   n.node_type, n.x_coord, n.y_coord,
                   n.room_id, n.facility_id, n.staircase_id,
                   n.door_angle, {node_restr_expr}, n.label, s.stair_code,
                   r.room_number AS live_room_number,
                   r.room_name AS live_room_name,
                   {fac_select}
            FROM navigation_nodes n
            JOIN floors f ON n.floor_id = f.id
            LEFT JOIN staircases s ON n.staircase_id = s.id
            LEFT JOIN rooms r ON n.room_id = r.id
            {fac_join}
            ORDER BY n.id ASC;"""
    ).fetchall()

    graph = NavigationGraph(
        staircases=staircases,
        restricted_room_ids=restricted_rooms,
        coordinate_scale=coord_scale,
        walking_speed_mps=walk_speed,
        stair_penalty_seconds=stair_pen,
        max_route_search_limit=max_limit,
    )

    for nr in node_rows:
        room_id = nr["room_id"]
        is_restr = bool(nr["is_restricted"]) or (room_id is not None and room_id in restricted_rooms)
        disp_label = _format_place_label(
            nr["live_room_number"],
            nr["live_room_name"],
            nr["live_facility_name"],
            nr["label"],
        )
        node = NavNode(
            id=nr["id"],
            floor_id=nr["floor_id"],
            floor_number=nr["floor_number"],
            floor_name=nr["floor_name"],
            node_type=nr["node_type"],
            x_coord=float(nr["x_coord"]),
            y_coord=float(nr["y_coord"]),
            room_id=room_id,
            facility_id=nr["facility_id"],
            staircase_id=nr["staircase_id"],
            door_angle=float(nr["door_angle"]) if nr["door_angle"] is not None else 0.0,
            is_restricted=is_restr,
            label=nr["label"],
            stair_code=nr["stair_code"],
            display_label=disp_label,
        )
        graph.nodes[node.id] = node
        graph.adjacency[node.id] = []
        if node.room_id is not None and node.node_type in ("room", "room_door"):
            graph.room_to_nodes.setdefault(node.room_id, []).append(node.id)
        if node.facility_id is not None:
            graph.facility_to_nodes.setdefault(node.facility_id, []).append(node.id)

    conn_ver_expr = "connection_verified" if "connection_verified" in edge_cols else "1 AS connection_verified"
    edge_rows = conn.execute(
        f"""SELECT id, start_node_id, end_node_id, distance_metres,
                   edge_type, is_blocked, is_verified, {conn_ver_expr}
            FROM navigation_edges
            ORDER BY id ASC;"""
    ).fetchall()

    for er in edge_rows:
        u = er["start_node_id"]
        v = er["end_node_id"]
        if u not in graph.nodes or v not in graph.nodes:
            continue
        is_blocked = bool(er["is_blocked"]) or (er["id"] in extra_blocked)
        edge = NavEdge(
            id=er["id"],
            start_node_id=u,
            end_node_id=v,
            distance_metres=float(er["distance_metres"]),
            edge_type=er["edge_type"],
            is_blocked=is_blocked,
            is_verified=bool(er["is_verified"]),
            connection_verified=bool(er["connection_verified"]),
        )
        graph.edges[edge.id] = edge
        graph.adjacency[u].append((v, edge))
        graph.adjacency[v].append((u, edge))

    return graph
