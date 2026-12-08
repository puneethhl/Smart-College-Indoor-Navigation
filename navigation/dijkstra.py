"""
navigation/dijkstra.py — Dijkstra Shortest-Path Engine
=======================================================
Computes the shortest valid indoor path between a source room and a
destination room across single or multiple floors using Dijkstra's algorithm.

Public Navigation Rules:
    - Never enters or transits restricted areas (e.g., Principal's Chamber).
    - Never traverses blocked edges (`is_blocked = 1`).
    - Never traverses unverified staircase connections (`connection_verified = 0`).
    - Never presents uncalibrated SVG units as physical metres.
"""

import heapq
from typing import Dict, List, Optional, Set, Tuple

from navigation.calibration import edge_routing_weight
from navigation.graph import NavEdge, NavNode, NavigationGraph
from navigation.route_builder import build_directions


NO_ACCESSIBLE_ROUTE_MSG = "No accessible route is currently available. Please contact the campus administration."


class RouteNotFoundError(Exception):
    """Raised when no valid walkable path exists between two rooms."""
    def __init__(self, message: str, code: str = "ROUTE_NOT_FOUND", user_message: str = NO_ACCESSIBLE_ROUTE_MSG):
        super().__init__(message)
        self.message = message
        self.code = code
        self.user_message = user_message


def _short_floor_label(floor_number: int) -> str:
    if floor_number == 0:
        return "G"
    if floor_number < 0:
        return f"B{abs(floor_number)}"
    return f"F{floor_number}"


def _format_duration(seconds: int) -> str:
    if seconds < 60:
        return f"{max(5, seconds)} sec"
    mins = seconds // 60
    rem = seconds % 60
    if rem == 0:
        return f"{mins} min"
    return f"{mins} min {rem} sec"


def _build_corridor_summary(path_nodes: List[NavNode], floor_transitions: List[Dict]) -> str:
    """Build a concise corridor and turning-point summary from actual graph nodes."""
    if not path_nodes:
        return "Direct arrival"
    if len(path_nodes) == 1:
        return f"Same location on {path_nodes[0].floor_name}"

    key_points: List[str] = []
    for n in path_nodes:
        if n.node_type == "corridor_intersection" and n.label:
            if not key_points or key_points[-1] != n.label:
                key_points.append(n.label)
        elif n.node_type == "stair_landing" and n.stair_code:
            tag = f"{n.stair_code} ({_short_floor_label(n.floor_number)})"
            if not key_points or key_points[-1] != tag:
                key_points.append(tag)

    if not key_points:
        floors = []
        for n in path_nodes:
            if not floors or floors[-1] != n.floor_name:
                floors.append(n.floor_name)
        return f"Direct corridor along {' → '.join(floors)}"

    return "Via " + " → ".join(key_points[:6]) + (" → …" if len(key_points) > 6 else "")


def build_route_result(
    source_room_id: int,
    dest_room_id: int,
    path_nodes: List[NavNode],
    path_edges: List[Tuple[NavNode, NavNode, NavEdge]],
    graph: NavigationGraph,
) -> Dict:
    """Assemble standardized route response dict with calibrated metres & honest disclosures."""
    horiz_edges = [(u, v, e) for u, v, e in path_edges if e.edge_type != "staircase" and u.floor_id == v.floor_id]
    stair_edges = [(u, v, e) for u, v, e in path_edges if e.edge_type == "staircase" or u.floor_id != v.floor_id]

    horiz_dist = sum(e.distance_metres for _, _, e in horiz_edges)
    verified_stair_dist = sum(e.distance_metres for _, _, e in stair_edges if e.is_verified)
    unverified_horiz_count = sum(1 for _, _, e in horiz_edges if not e.is_verified)
    unverified_stair_count = sum(1 for _, _, e in stair_edges if not e.is_verified)
    unverified_count = unverified_horiz_count + unverified_stair_count

    horizontal_calibrated = (len(horiz_edges) == 0) or (unverified_horiz_count == 0)
    all_edges_verified = (len(path_edges) == 0) or (unverified_count == 0)
    is_calibrated = all_edges_verified
    has_uncalibrated_segments = not all_edges_verified

    if horizontal_calibrated:
        total_distance = round(horiz_dist + verified_stair_dist, 1)
    else:
        total_distance = round(sum(e.distance_metres for _, _, e in path_edges), 2)

    routing_cost = round(sum(edge_routing_weight(e) for _, _, e in path_edges), 3)

    floors_involved: List[Dict] = []
    seen_floor_ids: Set[int] = set()
    for n in path_nodes:
        if n.floor_id not in seen_floor_ids:
            seen_floor_ids.add(n.floor_id)
            floors_involved.append({
                "id": n.floor_id,
                "floor_number": n.floor_number,
                "floor_name": n.floor_name,
                "short_label": _short_floor_label(n.floor_number),
            })

    floor_sequence: List[Dict] = []
    for n in path_nodes:
        if not floor_sequence or floor_sequence[-1]["id"] != n.floor_id:
            floor_sequence.append({
                "id": n.floor_id,
                "floor_number": n.floor_number,
                "floor_name": n.floor_name,
                "short_label": _short_floor_label(n.floor_number),
            })

    floor_transitions: List[Dict] = []
    unverified_stair_distance = unverified_stair_count > 0
    for from_n, to_n, edge in stair_edges:
        stair_meta = graph.staircases.get(from_n.staircase_id) if from_n.staircase_id else None
        stair_code = (
            from_n.stair_code
            or to_n.stair_code
            or (stair_meta["stair_code"] if stair_meta else "STAIR")
        )
        stair_label = (
            (stair_meta["label"] if stair_meta else None)
            or from_n.label
            or "Verified Staircase"
        )
        floor_transitions.append({
            "edge_id": edge.id,
            "stair_code": stair_code,
            "stair_label": stair_label,
            "from_floor_id": from_n.floor_id,
            "from_floor_number": from_n.floor_number,
            "from_floor_name": from_n.floor_name,
            "from_floor_short": _short_floor_label(from_n.floor_number),
            "to_floor_id": to_n.floor_id,
            "to_floor_number": to_n.floor_number,
            "to_floor_name": to_n.floor_name,
            "to_floor_short": _short_floor_label(to_n.floor_number),
            "from_x": from_n.x_coord,
            "from_y": from_n.y_coord,
            "to_x": to_n.x_coord,
            "to_y": to_n.y_coord,
            "transition_distance": round(edge.distance_metres, 2) if edge.is_verified else None,
            "is_verified": edge.is_verified,
            "connection_verified": edge.connection_verified,
        })

    if all_edges_verified:
        distance_unit = "metres"
        distance_display = f"{total_distance:.1f} m"
    elif horizontal_calibrated and unverified_stair_count > 0:
        distance_unit = "metres"
        distance_display = f"~{total_distance:.1f} m (approx., stairs uncalibrated)"
    else:
        distance_unit = "SVG units"
        distance_display = f"{total_distance} SVG units (uncalibrated)"

    stair_count = len(floor_transitions)
    if len(path_edges) == 0:
        est_seconds = 0
        walking_time_display = "0 sec (Same room)"
    elif horizontal_calibrated:
        walk_dist_m = horiz_dist + verified_stair_dist
        est_seconds = max(
            5,
            int(round((walk_dist_m / max(0.2, graph.walking_speed_mps)) + stair_count * graph.stair_penalty_seconds)),
        )
        walking_time_display = f"~{_format_duration(est_seconds)} (Estimated)"
    else:
        est_seconds = max(5, int(round((horiz_dist / 25.0) + stair_count * graph.stair_penalty_seconds)))
        walking_time_display = f"~{_format_duration(est_seconds)} (Estimated — uncalibrated SVG scale)"

    staircases_used: List[str] = []
    for tr in floor_transitions:
        s_desc = f"{tr['stair_code']} ({tr['stair_label']})"
        if s_desc not in staircases_used:
            staircases_used.append(s_desc)

    limitations: List[str] = []
    if not horizontal_calibrated and len(path_edges) > 0:
        limitations.append("Distances are in uncalibrated SVG units (physical metre calibration pending).")
    if unverified_stair_distance:
        limitations.append("Staircase travel distance is uncalibrated; displayed total reflects calibrated horizontal walking distance only.")
    if stair_count > 0:
        limitations.append(f"Uses {stair_count} staircase transition{'s' if stair_count > 1 else ''} (not step-free).")

    return {
        "source_room_id": source_room_id,
        "dest_room_id": dest_room_id,
        "nodes": [n.to_dict() for n in path_nodes],
        "edges": [edge.to_dict(from_n, to_n) for from_n, to_n, edge in path_edges],
        "total_distance": total_distance,
        "horizontal_distance_metres": round(horiz_dist, 1) if horizontal_calibrated else None,
        "routing_cost": routing_cost,
        "is_calibrated": is_calibrated,
        "horizontal_calibrated": horizontal_calibrated,
        "has_uncalibrated_segments": has_uncalibrated_segments,
        "unverified_stair_count": unverified_stair_count,
        "distance_unit": distance_unit,
        "distance_display": distance_display,
        "estimated_walking_time_seconds": est_seconds,
        "estimated_walking_time_display": walking_time_display,
        "floor_transition_count": stair_count,
        "staircase_transition_count": stair_count,
        "staircases_used": staircases_used,
        "corridor_summary": _build_corridor_summary(path_nodes, floor_transitions),
        "limitations": limitations,
        "all_edges_verified": all_edges_verified,
        "unverified_edge_count": unverified_count,
        "floors_involved": floors_involved,
        "floor_sequence": floor_sequence,
        "floor_transitions": floor_transitions,
        "directions": build_directions(path_nodes, path_edges, horizontal_calibrated),
    }


def find_shortest_path(
    graph: NavigationGraph,
    source_room_id: Optional[int] = None,
    dest_room_id: Optional[int] = None,
    excluded_edge_ids: Optional[Set[int]] = None,
    source_facility_id: Optional[int] = None,
    dest_facility_id: Optional[int] = None,
) -> Dict:
    """
    Execute Dijkstra's shortest-path algorithm between rooms or verified facilities,
    excluding restricted areas, blocked edges, and unverified staircase connections.
    """
    excluded = excluded_edge_ids or set()

    if (source_room_id is not None and source_room_id in graph.restricted_room_ids) or (
        dest_room_id is not None and dest_room_id in graph.restricted_room_ids
    ):
        raise RouteNotFoundError(
            f"{NO_ACCESSIBLE_ROUTE_MSG} (No valid walkable route: selected room is a restricted area.)",
            code="RESTRICTED_AREA",
        )

    source_nodes = graph.get_endpoint_nodes(room_id=source_room_id, facility_id=source_facility_id, include_restricted=False)
    dest_nodes_list = graph.get_endpoint_nodes(room_id=dest_room_id, facility_id=dest_facility_id, include_restricted=False)

    if not source_nodes:
        raise RouteNotFoundError(
            f"{NO_ACCESSIBLE_ROUTE_MSG} (Starting location has no public entrance node.)",
            code="SOURCE_UNMAPPED",
        )
    if not dest_nodes_list:
        raise RouteNotFoundError(
            f"{NO_ACCESSIBLE_ROUTE_MSG} (Destination location has no public entrance node.)",
            code="DEST_UNMAPPED",
        )

    dest_node_set = set(dest_nodes_list)

    same_endpoint = (
        (source_room_id is not None and source_room_id == dest_room_id and source_facility_id is None and dest_facility_id is None)
        or (source_facility_id is not None and source_facility_id == dest_facility_id and source_room_id is None and dest_room_id is None)
    )
    if same_endpoint:
        node = graph.nodes[source_nodes[0]]
        return build_route_result(source_room_id or 0, dest_room_id or 0, [node], [], graph)

    dist: Dict[int, float] = {}
    prev: Dict[int, Tuple[int, NavEdge]] = {}
    pq: List[Tuple[float, int]] = []

    for s_id in source_nodes:
        dist[s_id] = 0.0
        heapq.heappush(pq, (0.0, s_id))

    reached_dest_id: Optional[int] = None
    visited: Set[int] = set()

    while pq:
        cur_dist, u_id = heapq.heappop(pq)
        if u_id in visited or cur_dist > dist.get(u_id, float("inf")) + 1e-12:
            continue
        visited.add(u_id)

        if u_id in dest_node_set:
            reached_dest_id = u_id
            break

        for v_id, edge in graph.neighbors(
            u_id,
            include_blocked=False,
            include_restricted=False,
            include_unverified_connections=False,
        ):
            if edge.id in excluded:
                continue
            new_dist = cur_dist + edge_routing_weight(edge)
            if new_dist < dist.get(v_id, float("inf")):
                dist[v_id] = new_dist
                prev[v_id] = (u_id, edge)
                heapq.heappush(pq, (new_dist, v_id))

    if reached_dest_id is None:
        raise RouteNotFoundError(
            f"{NO_ACCESSIBLE_ROUTE_MSG} (No valid walkable route exists between the selected rooms.)",
            code="NO_PATH",
        )

    path_nodes: List[NavNode] = []
    path_edges: List[Tuple[NavNode, NavNode, NavEdge]] = []

    curr = reached_dest_id
    while curr in prev:
        parent_id, edge = prev[curr]
        path_nodes.append(graph.nodes[curr])
        path_edges.append((graph.nodes[parent_id], graph.nodes[curr], edge))
        curr = parent_id
    path_nodes.append(graph.nodes[curr])

    path_nodes.reverse()
    path_edges.reverse()

    return build_route_result(source_room_id or 0, dest_room_id or 0, path_nodes, path_edges, graph)
