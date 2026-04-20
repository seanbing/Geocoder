#!/usr/bin/env python
"""
基于 shp 格式的真实道路网络，构建候选点到需求点之间的最短通行时间矩阵。

核心建模思路：
1. 候选点和需求点都吸附到最近的道路线段上，而不是直接吸附到最近端点。
2. 每个吸附点都会在所属道路线上形成一个虚拟切分点。
3. 结果中会计入原始点位到吸附位置之间的离网接入时间。
4. 最终输出的矩阵单位为秒。
"""

from __future__ import annotations

import argparse
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Tuple

# 如果你想直接运行脚本而不通过命令行传参，
# 可以在这里填写本地文件路径。
DEFAULT_ROADS = r""
DEFAULT_CANDIDATES = r""
DEFAULT_DEMANDS = r""
DEFAULT_OUTPUT_CSV = r""


def import_dependencies():
    try:
        import geopandas as gpd
        import networkx as nx
        import pandas as pd
        from shapely import line_locate_point, line_interpolate_point
        from shapely.geometry import LineString, MultiLineString
        from shapely.ops import linemerge
        from shapely.strtree import STRtree
    except ImportError as exc:
        missing = str(exc).split()[-1].strip("'")
        raise SystemExit(
            "缺少依赖。请先安装 requirements，例如：\n"
            "    pip install -r requirements.txt\n"
            f"导入失败的模块：{missing}"
        ) from exc

    return {
        "gpd": gpd,
        "nx": nx,
        "pd": pd,
        "line_locate_point": line_locate_point,
        "line_interpolate_point": line_interpolate_point,
        "LineString": LineString,
        "MultiLineString": MultiLineString,
        "linemerge": linemerge,
        "STRtree": STRtree,
    }


@dataclass(frozen=True)
class EdgeInfo:
    edge_id: int
    start_node: str
    end_node: str
    length_m: float
    time_s: float
    geometry: object
    effective_speed_mps: float


@dataclass(frozen=True)
class SnapInfo:
    point_node: str
    snap_node: str
    edge_id: int
    distance_on_edge_m: float
    access_distance_m: float
    access_time_s: float


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="基于 shp 数据构建候选点到需求点的最短通行时间矩阵。"
    )
    parser.add_argument(
        "--roads",
        default=DEFAULT_ROADS or None,
        required=not bool(DEFAULT_ROADS),
        help="道路网络 shp 文件路径",
    )
    parser.add_argument(
        "--candidates",
        default=DEFAULT_CANDIDATES or None,
        required=not bool(DEFAULT_CANDIDATES),
        help="候选点 shp 文件路径",
    )
    parser.add_argument(
        "--demands",
        default=DEFAULT_DEMANDS or None,
        required=not bool(DEFAULT_DEMANDS),
        help="需求点或模拟点 shp 文件路径",
    )
    parser.add_argument(
        "--output-csv",
        default=DEFAULT_OUTPUT_CSV or None,
        required=not bool(DEFAULT_OUTPUT_CSV),
        help="输出时间矩阵 csv 文件路径",
    )

    parser.add_argument("--candidate-id-field", default=None, help="候选点 ID 字段名")
    parser.add_argument("--demand-id-field", default=None, help="需求点 ID 字段名")

    parser.add_argument("--road-time-field", default=None, help="道路通行时间字段名，单位为秒")
    parser.add_argument("--road-length-field", default=None, help="道路长度字段名，单位为米")
    parser.add_argument("--road-speed-field", default=None, help="道路速度字段名")
    parser.add_argument("--road-congestion-field", default=None, help="道路拥堵系数字段名")
    parser.add_argument(
        "--speed-unit",
        choices=["mps", "kph"],
        default="kph",
        help="道路速度字段的单位",
    )
    parser.add_argument(
        "--congestion-mode",
        choices=["divide_speed", "multiply_speed"],
        default="divide_speed",
        help=(
            "拥堵系数对速度的作用方式。"
            "'divide_speed' 表示 effective_speed = speed / congestion。"
            "'multiply_speed' 表示 effective_speed = speed * congestion。"
        ),
    )
    parser.add_argument(
        "--directed",
        action="store_true",
        help="将道路网络按有向图处理",
    )
    parser.add_argument(
        "--output-long-format",
        action="store_true",
        help="输出长表，而不是透视矩阵",
    )
    return parser.parse_args()


def validate_projected_crs(gdf, layer_name: str) -> None:
    if gdf.crs is None:
        raise ValueError(f"{layer_name} 没有定义 CRS，请先设置投影坐标系。")
    if getattr(gdf.crs, "is_geographic", False):
        raise ValueError(
            f"{layer_name} 当前使用的是地理坐标系 ({gdf.crs})。"
            "运行前请先将所有图层重投影到以米为单位的投影坐标系。"
        )


def ensure_same_crs(base_gdf, other_gdf):
    if other_gdf.crs != base_gdf.crs:
        return other_gdf.to_crs(base_gdf.crs)
    return other_gdf


def normalize_linestring(geometry, MultiLineString, LineString, linemerge):
    if geometry is None or geometry.is_empty:
        return None
    if isinstance(geometry, LineString):
        return geometry
    if isinstance(geometry, MultiLineString):
        merged = linemerge(geometry)
        if isinstance(merged, LineString):
            return merged
        longest = max(merged.geoms, key=lambda g: g.length)
        return longest
    raise TypeError(f"不支持的道路几何类型：{geometry.geom_type}")


def node_name_from_xy(x: float, y: float) -> str:
    return f"road::{x:.6f}::{y:.6f}"


def speed_to_mps(speed_value: float, unit: str) -> float:
    if unit == "mps":
        return speed_value
    if unit == "kph":
        return speed_value / 3.6
    raise ValueError(f"不支持的速度单位：{unit}")


def compute_effective_speed_mps(
    speed_value: float | None,
    congestion_value: float | None,
    congestion_mode: str,
    fallback_speed_mps: float | None = None,
) -> float:
    if speed_value is None:
        if fallback_speed_mps is None:
            raise ValueError("速度值缺失，且没有可用的后备有效速度。")
        base_speed = fallback_speed_mps
    else:
        base_speed = speed_value

    if congestion_value is None or congestion_value == 0:
        congestion_value = 1.0

    if congestion_mode == "divide_speed":
        effective = base_speed / congestion_value
    elif congestion_mode == "multiply_speed":
        effective = base_speed * congestion_value
    else:
        raise ValueError(f"不支持的拥堵模式：{congestion_mode}")

    if effective <= 0:
        raise ValueError("有效速度必须大于 0。")
    return effective


def numeric_value(row, field_name: str | None) -> float | None:
    if not field_name:
        return None
    value = row[field_name]
    if value is None:
        return None
    try:
        if math.isnan(value):
            return None
    except TypeError:
        pass
    return float(value)


def build_edges(roads_gdf, args, deps) -> Tuple[List[EdgeInfo], float]:
    LineString = deps["LineString"]
    MultiLineString = deps["MultiLineString"]
    linemerge = deps["linemerge"]

    edges: List[EdgeInfo] = []
    effective_speeds: List[float] = []

    for edge_id, row in roads_gdf.iterrows():
        line = normalize_linestring(row.geometry, MultiLineString, LineString, linemerge)
        if line is None:
            continue

        coords = list(line.coords)
        start_xy = coords[0]
        end_xy = coords[-1]
        start_node = node_name_from_xy(*start_xy)
        end_node = node_name_from_xy(*end_xy)

        length_m = numeric_value(row, args.road_length_field)
        if length_m is None:
            length_m = float(line.length)
        if length_m <= 0:
            continue

        time_s = numeric_value(row, args.road_time_field)
        speed_raw = numeric_value(row, args.road_speed_field)
        congestion_raw = numeric_value(row, args.road_congestion_field)

        effective_speed_mps = None
        if speed_raw is not None:
            speed_mps = speed_to_mps(speed_raw, args.speed_unit)
            effective_speed_mps = compute_effective_speed_mps(
                speed_value=speed_mps,
                congestion_value=congestion_raw,
                congestion_mode=args.congestion_mode,
            )

        if time_s is None:
            if effective_speed_mps is None:
                raise ValueError(
                    "无法计算道路通行时间。请提供 --road-time-field，"
                    "或者同时提供 --road-speed-field 和可选的 --road-congestion-field。"
                )
            time_s = length_m / effective_speed_mps
        elif effective_speed_mps is None:
            effective_speed_mps = length_m / time_s

        if time_s <= 0:
            continue

        effective_speeds.append(effective_speed_mps)
        edges.append(
            EdgeInfo(
                edge_id=int(edge_id),
                start_node=start_node,
                end_node=end_node,
                length_m=float(length_m),
                time_s=float(time_s),
                geometry=line,
                effective_speed_mps=float(effective_speed_mps),
            )
        )

    if not edges:
        raise ValueError("输入的道路网络中没有构建出有效道路边。")

    fallback_speed = sum(effective_speeds) / len(effective_speeds)
    return edges, fallback_speed


def load_points(gdf, id_field: str | None, prefix: str):
    rows = []
    for idx, row in gdf.iterrows():
        point_id = row[id_field] if id_field else idx
        geometry = row.geometry
        if geometry is None or geometry.is_empty:
            continue
        rows.append(
            {
                "point_id": str(point_id),
                "point_node": f"{prefix}::{point_id}",
                "geometry": geometry,
            }
        )
    return rows


def build_snap_table(points: List[dict], edges: List[EdgeInfo], deps, fallback_speed_mps: float):
    line_locate_point = deps["line_locate_point"]
    line_interpolate_point = deps["line_interpolate_point"]
    STRtree = deps["STRtree"]

    geometries = [edge.geometry for edge in edges]
    tree = STRtree(geometries)
    geom_id_to_edge = {id(edge.geometry): edge for edge in edges}

    snaps: List[SnapInfo] = []
    edge_to_snap_nodes: Dict[int, List[Tuple[float, str]]] = {edge.edge_id: [] for edge in edges}

    for item in points:
        point_geom = item["geometry"]
        nearest_geom = tree.nearest(point_geom)
        if isinstance(nearest_geom, (int,)):
            edge = edges[int(nearest_geom)]
            nearest_line = edge.geometry
        else:
            nearest_line = nearest_geom
            edge = geom_id_to_edge[id(nearest_line)]

        distance_on_edge_m = float(line_locate_point(nearest_line, point_geom))
        snapped_point = line_interpolate_point(nearest_line, distance_on_edge_m)
        access_distance_m = float(point_geom.distance(snapped_point))

        effective_speed = edge.effective_speed_mps if edge.effective_speed_mps > 0 else fallback_speed_mps
        access_time_s = access_distance_m / effective_speed if access_distance_m > 0 else 0.0

        snap_node = f"snap::{item['point_node']}"
        snap = SnapInfo(
            point_node=item["point_node"],
            snap_node=snap_node,
            edge_id=edge.edge_id,
            distance_on_edge_m=distance_on_edge_m,
            access_distance_m=access_distance_m,
            access_time_s=access_time_s,
        )
        snaps.append(snap)
        edge_to_snap_nodes[edge.edge_id].append((distance_on_edge_m, snap_node))

    return snaps, edge_to_snap_nodes


def build_graph(edges: List[EdgeInfo], snaps: List[SnapInfo], edge_to_snap_nodes: Dict[int, List[Tuple[float, str]]], deps, directed: bool):
    nx = deps["nx"]
    graph = nx.DiGraph() if directed else nx.Graph()
    for edge in edges:
        chain = [(0.0, edge.start_node)]
        chain.extend(edge_to_snap_nodes.get(edge.edge_id, []))
        chain.append((edge.length_m, edge.end_node))
        chain.sort(key=lambda x: (x[0], x[1]))

        for (dist_a, node_a), (dist_b, node_b) in zip(chain[:-1], chain[1:]):
            segment_length = dist_b - dist_a
            if segment_length < 0:
                raise ValueError("吸附后出现了负的线段长度。")
            segment_time = 0.0 if edge.length_m == 0 else edge.time_s * (segment_length / edge.length_m)

            if not graph.has_edge(node_a, node_b) or segment_time < graph[node_a][node_b]["weight"]:
                graph.add_edge(node_a, node_b, weight=segment_time)
            if directed:
                if not graph.has_edge(node_b, node_a) or segment_time < graph[node_b][node_a]["weight"]:
                    graph.add_edge(node_b, node_a, weight=segment_time)

    for snap in snaps:
        graph.add_edge(snap.point_node, snap.snap_node, weight=snap.access_time_s)
        if directed:
            graph.add_edge(snap.snap_node, snap.point_node, weight=snap.access_time_s)
        else:
            graph.add_edge(snap.snap_node, snap.point_node, weight=snap.access_time_s)

    return graph


def compute_matrix(graph, candidate_rows, demand_rows, deps):
    nx = deps["nx"]
    records = []
    demand_nodes = {item["point_node"]: item["point_id"] for item in demand_rows}

    for candidate in candidate_rows:
        source_node = candidate["point_node"]
        distances = nx.single_source_dijkstra_path_length(graph, source_node, weight="weight")
        for demand_node, demand_id in demand_nodes.items():
            travel_time_s = distances.get(demand_node, math.inf)
            records.append(
                {
                    "candidate_id": candidate["point_id"],
                    "demand_id": demand_id,
                    "travel_time_s": None if math.isinf(travel_time_s) else float(travel_time_s),
                }
            )
    return records


def save_output(records, output_csv: str, long_format: bool, deps):
    pd = deps["pd"]
    df = pd.DataFrame(records)
    output_path = Path(output_csv)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if long_format:
        df.to_csv(output_path, index=False, encoding="utf-8-sig")
        return df

    matrix = df.pivot(index="candidate_id", columns="demand_id", values="travel_time_s")
    matrix.to_csv(output_path, encoding="utf-8-sig")
    return matrix


def main():
    args = parse_args()
    deps = import_dependencies()
    gpd = deps["gpd"]

    roads = gpd.read_file(args.roads)
    candidates = gpd.read_file(args.candidates)
    demands = gpd.read_file(args.demands)

    validate_projected_crs(roads, "roads")
    candidates = ensure_same_crs(roads, candidates)
    demands = ensure_same_crs(roads, demands)

    validate_projected_crs(candidates, "candidates")
    validate_projected_crs(demands, "demands")

    edges, fallback_speed_mps = build_edges(roads, args, deps)
    candidate_rows = load_points(candidates, args.candidate_id_field, "candidate")
    demand_rows = load_points(demands, args.demand_id_field, "demand")

    all_points = candidate_rows + demand_rows
    snaps, edge_to_snap_nodes = build_snap_table(all_points, edges, deps, fallback_speed_mps)
    graph = build_graph(edges, snaps, edge_to_snap_nodes, deps, directed=args.directed)
    records = compute_matrix(graph, candidate_rows, demand_rows, deps)
    save_output(records, args.output_csv, args.output_long_format, deps)

    print(f"计算完成，输出已保存到：{Path(args.output_csv).resolve()}")
    print(f"候选点数：{len(candidate_rows)} | 需求点数：{len(demand_rows)} | 道路数：{len(edges)}")


if __name__ == "__main__":
    main()
