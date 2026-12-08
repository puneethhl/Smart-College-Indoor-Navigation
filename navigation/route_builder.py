"""
navigation/route_builder.py — Coordinate-Derived Turn-by-Turn Directions
=========================================================================
Generates concise, human-readable turn-by-turn navigation instructions strictly
from verified graph nodes, edges, and 2D SVG coordinates.

Turn classification uses the exact 2D vector cross/dot product in SVG space
(X right, Y down):
    - cross > 0 (angle +25 deg to +155 deg)  -> "Turn right"
    - cross < 0 (angle -25 deg to -155 deg)  -> "Turn left"
    - |angle| <= 25 deg                      -> "Continue straight"
    - |angle| >= 155 deg                     -> "Turn around"

No left/right directions or walking instructions are ever invented without
underlying graph geometry. Raw internal node/staircase codes and uncalibrated
SVG-unit measurements are excluded from user-facing step sentences.
"""

import math
from typing import Dict, List, Optional, Tuple

from navigation.graph import NavEdge, NavNode


def _turn_direction(p0: NavNode, p1: NavNode, p2: NavNode) -> Tuple[str, float]:
    """
    Compute turn direction at vertex p1 when moving p0 -> p1 -> p2 in SVG space (Y-down).
    Returns (turn_type, angle_degrees).
    """
    v1x = p1.x_coord - p0.x_coord
    v1y = p1.y_coord - p0.y_coord
    v2x = p2.x_coord - p1.x_coord
    v2y = p2.y_coord - p1.y_coord

    len1 = math.hypot(v1x, v1y)
    len2 = math.hypot(v2x, v2y)
    if len1 < 1e-6 or len2 < 1e-6:
        return "straight", 0.0

    cross = v1x * v2y - v1y * v2x
    dot = v1x * v2x + v1y * v2y
    angle_deg = math.degrees(math.atan2(cross, dot))

    if abs(angle_deg) <= 25.0:
        return "straight", round(angle_deg, 1)
    if abs(angle_deg) >= 155.0:
        return "u_turn", round(angle_deg, 1)
    if angle_deg > 0:
        return "right", round(angle_deg, 1)
    return "left", round(angle_deg, 1)


def _is_stair_node(node: NavNode) -> bool:
    return (
        node.node_type == "staircase"
        or node.staircase_id is not None
        or bool(node.stair_code)
    )


def _is_vertical_edge(u: NavNode, v: NavNode, edge: NavEdge) -> bool:
    return u.floor_id != v.floor_id or edge.edge_type == "staircase"


def _vertical_stair_edge_index(
    path_edges: List[Tuple[NavNode, NavNode, NavEdge]],
    start_idx: int,
) -> Optional[int]:
    """
    If `start_idx` enters a stair branch (1-2 horizontal stair_entry/landing hops)
    that leads directly into a vertical staircase transition, return the index of
    that vertical staircase edge; otherwise return None.
    """
    for offset in (1, 2):
        vert_idx = start_idx + offset
        if vert_idx >= len(path_edges):
            break
        intermediate_ok = all(
            not _is_vertical_edge(*path_edges[j]) and _is_stair_node(path_edges[j][1])
            for j in range(start_idx, vert_idx)
        )
        if intermediate_ok and _is_vertical_edge(*path_edges[vert_idx]):
            return vert_idx
    return None


def _place_name(node: NavNode, fallback: str = "selected location") -> str:
    return (node.display_label or node.label or fallback).strip()


def build_directions(
    path_nodes: List[NavNode],
    path_edges: List[Tuple[NavNode, NavNode, NavEdge]],
    all_edges_verified: bool,
) -> List[Dict]:
    """
    Build concise, ordered turn-by-turn instructions directly from verified
    Dijkstra path nodes and edges.
    """
    unit = "m" if all_edges_verified else "SVG units"
    straight_threshold = 4.0 if all_edges_verified else 60.0

    if not path_nodes:
        return []

    start_node = path_nodes[0]
    start_label = _place_name(start_node, "origin room")

    if len(path_nodes) == 1:
        return [{
            "step_number": 1,
            "action": "start_and_arrive",
            "instruction": f"You are already at {start_label}.",
            "floor_id": start_node.floor_id,
            "floor_name": start_node.floor_name,
            "node_id": start_node.id,
            "x_coord": start_node.x_coord,
            "y_coord": start_node.y_coord,
            "distance": 0.0,
            "unit": unit,
            "is_stair_transition": False,
        }]

    dest_node = path_nodes[-1]
    dest_label = _place_name(dest_node, "destination")

    steps: List[Dict] = []

    def add_step(
        action: str,
        instruction: str,
        node: NavNode,
        distance: float = 0.0,
        is_stair: bool = False,
        extra: Optional[Dict] = None,
    ) -> None:
        if (
            not is_stair
            and action in ("walk", "approach")
            and steps
            and steps[-1]["instruction"] == instruction
            and steps[-1]["floor_id"] == node.floor_id
        ):
            steps[-1]["distance"] = round(steps[-1]["distance"] + distance, 2)
            return
        entry = {
            "step_number": len(steps) + 1,
            "action": action,
            "instruction": instruction,
            "floor_id": node.floor_id,
            "floor_name": node.floor_name,
            "node_id": node.id,
            "x_coord": node.x_coord,
            "y_coord": node.y_coord,
            "distance": round(distance, 2),
            "unit": unit,
            "is_stair_transition": is_stair,
        }
        if extra:
            entry.update(extra)
        steps.append(entry)

    add_step("start", f"Start at {start_label}.", start_node)

    accum_dist = 0.0
    seg_start_idx = 0
    directed_into_stair_at_idx: Optional[int] = None
    directed_into_dest_at_idx: Optional[int] = None

    for i, (u, v, edge) in enumerate(path_edges):
        if _is_vertical_edge(u, v, edge):
            if accum_dist > 0 and i > seg_start_idx and directed_into_stair_at_idx != i:
                add_step("walk", "Follow signs to the staircase.", u, distance=accum_dist)
            accum_dist = 0.0
            directed_into_stair_at_idx = None

            stair_code = u.stair_code or v.stair_code or "Staircase"
            dir_word = "up" if v.floor_number > u.floor_number else "down"
            prev_was_stair = bool(steps and steps[-1].get("is_stair_transition"))
            if prev_was_stair:
                stair_inst = f"Continue {dir_word} the stairs to {v.floor_name} and confirm at the landing."
            else:
                stair_inst = f"Take the stairs {dir_word} to {v.floor_name} and confirm at the landing."
            add_step(
                "staircase",
                stair_inst,
                u,
                distance=edge.distance_metres,
                is_stair=True,
                extra={
                    "to_floor_id": v.floor_id,
                    "to_floor_name": v.floor_name,
                    "stair_code": stair_code,
                    "direction": dir_word,
                    "is_continuation": prev_was_stair,
                    "requires_confirmation": True,
                },
            )
            seg_start_idx = i + 1
            continue

        accum_dist += edge.distance_metres

        if i + 1 < len(path_edges):
            next_u, next_v, next_edge = path_edges[i + 1]
            if not _is_vertical_edge(next_u, next_v, next_edge):
                turn, _ = _turn_direction(u, v, next_v)
                target_vert_idx = _vertical_stair_edge_index(path_edges, i + 1)
                next_leads_to_taken_stair = target_vert_idx is not None
                next_is_dest = (next_v.id == dest_node.id and i + 1 == len(path_edges) - 1)

                if u.node_type in ("room_door", "facility") and v.node_type == "corridor_waypoint":
                    if turn == "right":
                        inst = "Exit and turn right."
                    elif turn == "left":
                        inst = "Exit and turn left."
                    elif turn == "u_turn":
                        inst = "Exit and turn around."
                    else:
                        inst = "Exit and continue straight."
                    add_step(f"exit_{turn}", inst, v, distance=accum_dist)
                    accum_dist = 0.0
                    seg_start_idx = i + 1
                    if next_leads_to_taken_stair:
                        directed_into_stair_at_idx = target_vert_idx
                    if next_is_dest:
                        directed_into_dest_at_idx = i + 1

                elif _is_stair_node(u) and turn in ("left", "right", "u_turn"):
                    if turn == "right":
                        inst = "Turn right into the corridor."
                    elif turn == "left":
                        inst = "Turn left into the corridor."
                    else:
                        inst = "Turn around into the corridor."
                    add_step(f"turn_{turn}", inst, v, distance=accum_dist)
                    accum_dist = 0.0
                    seg_start_idx = i + 1
                    if next_leads_to_taken_stair:
                        directed_into_stair_at_idx = target_vert_idx
                    if next_is_dest:
                        directed_into_dest_at_idx = i + 1

                elif turn in ("left", "right", "u_turn"):
                    turn_verb = (
                        "turn right" if turn == "right"
                        else "turn left" if turn == "left"
                        else "turn around"
                    )
                    turn_cap = turn_verb[0].upper() + turn_verb[1:]

                    if next_leads_to_taken_stair:
                        if accum_dist >= straight_threshold:
                            inst = f"Continue straight, then {turn_verb} toward the staircase."
                        else:
                            inst = f"{turn_cap} toward the staircase."
                        directed_into_stair_at_idx = target_vert_idx
                    elif next_is_dest:
                        if accum_dist >= straight_threshold:
                            inst = f"Continue straight, then {turn_verb}."
                        else:
                            inst = f"{turn_cap}."
                        directed_into_dest_at_idx = i + 1
                    else:
                        if accum_dist >= straight_threshold:
                            inst = f"Continue straight, then {turn_verb}."
                        else:
                            inst = f"{turn_cap} at the corridor."

                    add_step(f"turn_{turn}", inst, v, distance=accum_dist)
                    accum_dist = 0.0
                    seg_start_idx = i + 1

    remaining_edges = len(path_edges) - seg_start_idx
    if accum_dist > 0 and directed_into_dest_at_idx != len(path_edges) - 1:
        if remaining_edges >= 2 or (steps and steps[-1]["action"] not in ("exit_straight", "turn_left", "turn_right", "turn_u_turn")):
            add_step("approach", "Continue straight.", dest_node, distance=accum_dist)

    add_step("arrive", f"Arrive at {dest_label}.", dest_node)

    return steps
