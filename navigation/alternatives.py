"""
navigation/alternatives.py — Yen's K-Shortest Loopless Paths Engine
==================================================================
Computes distinct, strictly loopless indoor routes between a source room and
destination room using Yen's algorithm backed by Dijkstra.

Guarantees:
    - Route 0 is always the globally shortest valid public path.
    - Alternative routes never repeat any node (strictly loopless).
    - Restricted areas (including Principal's Chamber) are strictly excluded.
    - Blocked edges (`is_blocked = 1`) are never traversed.
    - Unverified staircase connections (`connection_verified = 0`) are excluded.
    - Reports exact `is_exhaustive` status by checking whether a (K+1)-th candidate exists.
"""

import heapq
from typing import Dict, List, Optional, Set, Tuple

from navigation.calibration import edge_routing_weight
from navigation.dijkstra import NO_ACCESSIBLE_ROUTE_MSG, RouteNotFoundError, build_route_result
from navigation.graph import NavEdge, NavNode, NavigationGraph


def _dijkstra_segment(
    graph: NavigationGraph,
    start_node_id: int,
    dest_node_set: Set[int],
    excluded_nodes: Set[int],
    excluded_edges: Set[int],
) -> Optional[Tuple[List[NavNode], List[Tuple[NavNode, NavNode, NavEdge]], float]]:
    """
    Run public-safe Dijkstra from `start_node_id` to any node in `dest_node_set`,
    excluding restricted nodes, blocked edges, unverified staircase connections,
    plus Yen's `excluded_nodes` and `excluded_edges`.
    """
    if start_node_id in excluded_nodes or graph.nodes[start_node_id].is_restricted:
        return None

    dist: Dict[int, float] = {start_node_id: 0.0}
    prev: Dict[int, Tuple[int, NavEdge]] = {}
    pq: List[Tuple[float, int]] = [(0.0, start_node_id)]
    visited: Set[int] = set()
    reached: Optional[int] = None

    while pq:
        cur_dist, u_id = heapq.heappop(pq)
        if u_id in visited or cur_dist > dist.get(u_id, float("inf")) + 1e-12:
            continue
        visited.add(u_id)

        if u_id in dest_node_set:
            reached = u_id
            break

        for v_id, edge in graph.neighbors(
            u_id,
            include_blocked=False,
            include_restricted=False,
            include_unverified_connections=False,
        ):
            if edge.id in excluded_edges or v_id in excluded_nodes:
                continue
            new_dist = cur_dist + edge_routing_weight(edge)
            if new_dist < dist.get(v_id, float("inf")):
                dist[v_id] = new_dist
                prev[v_id] = (u_id, edge)
                heapq.heappush(pq, (new_dist, v_id))

    if reached is None:
        return None

    nodes: List[NavNode] = []
    edges: List[Tuple[NavNode, NavNode, NavEdge]] = []
    curr = reached
    while curr in prev:
        parent_id, edge = prev[curr]
        nodes.append(graph.nodes[curr])
        edges.append((graph.nodes[parent_id], graph.nodes[curr], edge))
        curr = parent_id
    nodes.append(graph.nodes[curr])

    nodes.reverse()
    edges.reverse()
    cost = sum(edge_routing_weight(e) for _, _, e in edges)
    return nodes, edges, cost


def _route_label(idx: int) -> str:
    if idx == 0:
        return "Shortest Route"
    return f"Alternative Route {idx}"


def find_k_shortest_paths_with_meta(
    graph: NavigationGraph,
    source_room_id: Optional[int] = None,
    dest_room_id: Optional[int] = None,
    k: int = 10,
    excluded_edge_ids: Optional[Set[int]] = None,
    source_facility_id: Optional[int] = None,
    dest_facility_id: Optional[int] = None,
) -> Dict:
    """
    Find up to `k` shortest loopless public paths using Yen's algorithm,
    probing one step past `k` to determine mathematically whether the search
    was exhaustive (`is_exhaustive = True` iff no (k+1)-th valid route exists).
    """
    if k < 1:
        k = 1

    if (source_room_id is not None and source_room_id in graph.restricted_room_ids) or (
        dest_room_id is not None and dest_room_id in graph.restricted_room_ids
    ):
        raise RouteNotFoundError(
            f"{NO_ACCESSIBLE_ROUTE_MSG} (No valid walkable route: selected room is a restricted area.)",
            code="RESTRICTED_AREA",
        )

    base_excluded = set(excluded_edge_ids or set())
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
        single = build_route_result(source_room_id or 0, dest_room_id or 0, [node], [], graph)
        single["route_index"] = 0
        single["route_number"] = 1
        single["route_label"] = _route_label(0)
        return {
            "routes": [single],
            "is_exhaustive": True,
            "has_more_routes": False,
            "search_limit": k,
        }

    best_first = None
    other_door_paths = []
    for s_id in source_nodes:
        res = _dijkstra_segment(graph, s_id, dest_node_set, set(), base_excluded)
        if res is not None:
            if best_first is None or res[2] < best_first[2]:
                if best_first is not None:
                    other_door_paths.append(best_first)
                best_first = res
            else:
                other_door_paths.append(res)

    if best_first is None:
        raise RouteNotFoundError(
            f"{NO_ACCESSIBLE_ROUTE_MSG} (No valid walkable route exists between the selected rooms.)",
            code="NO_PATH",
        )

    accepted: List[Tuple[List[NavNode], List[Tuple[NavNode, NavNode, NavEdge]], float]] = [best_first]
    accepted_node_sigs: Set[Tuple[int, ...]] = {tuple(n.id for n in best_first[0])}

    candidates_heap: List[Tuple[float, Tuple[int, ...], List[NavNode], List[Tuple[NavNode, NavNode, NavEdge]]]] = []
    candidate_sigs: Set[Tuple[int, ...]] = set()

    for p_nodes, p_edges, p_cost in other_door_paths:
        sig = tuple(n.id for n in p_nodes)
        if sig not in accepted_node_sigs and sig not in candidate_sigs:
            candidate_sigs.add(sig)
            heapq.heappush(candidates_heap, (p_cost, sig, p_nodes, p_edges))

    probe_target = k + 1
    for k_idx in range(1, probe_target):
        prev_nodes, prev_edges, _ = accepted[k_idx - 1]

        for i in range(len(prev_nodes) - 1):
            spur_node = prev_nodes[i]
            root_nodes = prev_nodes[: i + 1]
            root_edges = prev_edges[:i]
            root_sig = tuple(n.id for n in root_nodes)

            removed_edges = set(base_excluded)
            for acc_nodes, acc_edges, _ in accepted:
                if len(acc_nodes) > i and tuple(n.id for n in acc_nodes[: i + 1]) == root_sig:
                    if i < len(acc_edges):
                        removed_edges.add(acc_edges[i][2].id)

            removed_nodes = {n.id for n in root_nodes[:-1]}

            spur_res = _dijkstra_segment(
                graph,
                spur_node.id,
                dest_node_set,
                removed_nodes,
                removed_edges,
            )
            if spur_res is None:
                continue

            spur_nodes, spur_edges, _ = spur_res
            total_nodes = root_nodes[:-1] + spur_nodes
            total_edges = root_edges + spur_edges
            total_sig = tuple(n.id for n in total_nodes)

            if len(set(total_sig)) != len(total_sig):
                continue

            if total_sig not in accepted_node_sigs and total_sig not in candidate_sigs:
                total_cost = sum(edge_routing_weight(e) for _, _, e in total_edges)
                candidate_sigs.add(total_sig)
                heapq.heappush(candidates_heap, (total_cost, total_sig, total_nodes, total_edges))

        if not candidates_heap:
            break

        _, next_sig, next_nodes, next_edges = heapq.heappop(candidates_heap)
        best_cost = sum(edge_routing_weight(e) for _, _, e in next_edges)
        accepted.append((next_nodes, next_edges, best_cost))
        accepted_node_sigs.add(next_sig)

    has_more = len(accepted) > k
    final_accepted = accepted[:k]

    results: List[Dict] = []
    for idx, (r_nodes, r_edges, _) in enumerate(final_accepted):
        payload = build_route_result(source_room_id or 0, dest_room_id or 0, r_nodes, r_edges, graph)
        payload["route_index"] = idx
        payload["route_number"] = idx + 1
        payload["route_label"] = _route_label(idx)
        results.append(payload)

    return {
        "routes": results,
        "is_exhaustive": not has_more,
        "has_more_routes": has_more,
        "search_limit": k,
    }


def find_k_shortest_paths(
    graph: NavigationGraph,
    source_room_id: int,
    dest_room_id: int,
    k: int = 3,
    excluded_edge_ids: Optional[Set[int]] = None,
) -> List[Dict]:
    """Compatibility wrapper returning the ordered list of up to `k` loopless route dicts."""
    meta = find_k_shortest_paths_with_meta(
        graph, source_room_id, dest_room_id, k=k, excluded_edge_ids=excluded_edge_ids
    )
    return meta["routes"]
