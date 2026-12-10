"""Build an Excalidraw scene from a compiled LangGraph graph.

Pure construction only: no file I/O, no subprocess, no LLM. Callers write
the returned scene dict to ``artifacts/graph.excalidraw`` and may render
it offline with the mcp-excalidraw-server CLI ``render`` command.

Edges are emitted as unbound arrows with explicit relative points so the
rendered layout is exactly the layout computed here; node positions are
regenerated from ``_LAYOUT`` on every run instead of being hand-edited in
the scene file.
"""

from typing import Any

_FIXED_UPDATED = 1_700_000_000_000
_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"

# node id -> (x, y, width, height); main flow row at y=360, review fan-out
# targets stacked above (y=120) and below (y=580).
_LAYOUT: dict[str, tuple[int, int, int, int]] = {
    "__start__": (20, 360, 170, 64),
    "func_require": (260, 360, 220, 64),
    "scoreFr": (550, 360, 180, 64),
    "wrapup": (800, 360, 170, 64),
    "review": (1040, 360, 170, 64),
    "classify_review": (1280, 360, 240, 64),
    "prepare_save": (1590, 360, 190, 64),
    "tools": (1850, 360, 150, 64),
    "__end__": (2070, 360, 170, 64),
    "answer": (1280, 120, 170, 64),
    "redirect": (1590, 120, 170, 64),
    "reset": (1040, 580, 170, 64),
    "improve": (1280, 580, 170, 64),
}

_DISPLAY_LABELS = {"__start__": "START", "__end__": "END"}
_ELLIPSE_IDS = {"__start__", "__end__"}

# stroke / fill pairs (solid pastel fill, darker stroke)
_STYLE_BLUE = ("#1971c2", "#dbe4ff")
_STYLE_PURPLE = ("#9c36b5", "#eebefa")
_STYLE_GREEN = ("#2f9e44", "#b2f2bb")
_STYLE_GRAY = ("#868e96", "#e9ecef")
_STYLE_BY_ID = {
    "__start__": _STYLE_GRAY,
    "__end__": _STYLE_PURPLE,
    "classify_review": _STYLE_PURPLE,
    "tools": _STYLE_GREEN,
}
_LABEL_COLOR = "#1f2937"
_DIRECT_COLOR = "#1e1e1e"
_CONDITIONAL_COLOR = "#495057"
# Edge labels worth showing; longer condition names are omitted on purpose
# (they would overflow the arrow midpoint on dense diagrams).
_EDGE_LABELS = {"ask", "save"}
_GAP = 8


def _index(i: int) -> str:
    if i < 62:
        return "a" + _ALPHABET[i]
    return "a" + _ALPHABET[i // 62] + _ALPHABET[i % 62]


class _Builder:
    def __init__(self) -> None:
        self.elements: list[dict[str, Any]] = []
        self._count = 0

    def _next(self) -> tuple[str, int, int]:
        i = self._count
        self._count += 1
        seed = 1_000_003 + i * 79_619
        return _index(i), seed, seed + 13

    def _base(
        self,
        element_id: str,
        element_type: str,
        x: float,
        y: float,
        width: float,
        height: float,
        stroke: str,
        background: str,
    ) -> dict[str, Any]:
        index, seed, nonce = self._next()
        return {
            "id": element_id,
            "type": element_type,
            "x": x,
            "y": y,
            "width": width,
            "height": height,
            "angle": 0,
            "backgroundColor": background,
            "boundElements": [],
            "fillStyle": "solid",
            "frameId": None,
            "groupIds": [],
            "index": index,
            "isDeleted": False,
            "link": None,
            "locked": False,
            "opacity": 100,
            "roughness": 1,
            "roundness": {"type": 3} if element_type == "rectangle" else None,
            "seed": seed,
            "strokeColor": stroke,
            "strokeStyle": "solid",
            "strokeWidth": 2,
            "updated": _FIXED_UPDATED,
            "version": 1,
            "versionNonce": nonce,
        }

    def add_shape(
        self,
        node_id: str,
        box: tuple[int, int, int, int],
    ) -> dict[str, Any]:
        x, y, w, h = box
        stroke, fill = _STYLE_BY_ID.get(node_id, _STYLE_BLUE)
        element_type = "ellipse" if node_id in _ELLIPSE_IDS else "rectangle"
        shape = self._base(
            f"node-{node_id}", element_type, x, y, w, h, stroke, fill
        )
        label = _DISPLAY_LABELS.get(node_id, node_id)
        text = self._base(
            f"node-{node_id}-label",
            "text",
            x + 8,
            y + (h - 25) / 2,
            w - 16,
            25,
            _LABEL_COLOR,
            "transparent",
        )
        text.update(
            {
                "autoResize": True,
                "containerId": f"node-{node_id}",
                "fontFamily": 5,
                "fontSize": 20,
                "lineHeight": 1.25,
                "originalText": label,
                "text": label,
                "textAlign": "center",
                "verticalAlign": "middle",
            }
        )
        shape["boundElements"] = [{"id": text["id"], "type": "text"}]
        self.elements.append(shape)
        self.elements.append(text)
        return shape

    def add_text(
        self,
        element_id: str,
        x: float,
        y: float,
        w: float,
        h: float,
        text_value: str,
        font_size: int,
        color: str = _LABEL_COLOR,
    ) -> None:
        text = self._base(
            element_id, "text", x, y, w, h, color, "transparent"
        )
        text.update(
            {
                "autoResize": True,
                "containerId": None,
                "fontFamily": 5,
                "fontSize": font_size,
                "lineHeight": 1.25,
                "originalText": text_value,
                "text": text_value,
                "textAlign": "left",
                "verticalAlign": "top",
            }
        )
        self.elements.append(text)

    def add_arrow(
        self,
        element_id: str,
        start: tuple[int, int],
        points: list[list[int]],
        conditional: bool,
        elbowed: bool = False,
        rounded: bool = False,
    ) -> None:
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        arrow = self._base(
            element_id,
            "arrow",
            start[0],
            start[1],
            max(xs) - min(xs),
            max(ys) - min(ys),
            _CONDITIONAL_COLOR if conditional else _DIRECT_COLOR,
            "transparent",
        )
        arrow.update(
            {
                "boundElements": [],
                "elbowed": elbowed,
                "endArrowhead": "arrow",
                "endBinding": None,
                "lastCommittedPoint": None,
                "points": points,
                "roundness": {"type": 2} if rounded else None,
                "startArrowhead": None,
                "startBinding": None,
                "strokeStyle": "dashed" if conditional else "solid",
            }
        )
        self.elements.append(arrow)


def _rel_points(
    start: tuple[int, int], waypoints: list[tuple[int, int]]
) -> list[list[int]]:
    """Points relative to ``start`` (first point is always [0, 0])."""
    return [[x - start[0], y - start[1]] for x, y in [start, *waypoints]]


def _route_edge(
    src: tuple[int, int, int, int],
    dst: tuple[int, int, int, int],
    lane: tuple[int, int] | None,
    warnings: list[str],
    edge_name: str,
) -> tuple[tuple[int, int], list[list[int]], bool, bool]:
    """Return (start point, relative points, elbowed, rounded) for an edge.

    ``lane`` is (channel_y, entry_offset_from_dst_left) for return edges
    that must travel along a dedicated horizontal channel.
    """
    sx, sy, sw, sh = src
    dx, dy, dw, dh = dst
    scx, scy = sx + sw // 2, sy + sh // 2
    dcx, dcy = dx + dw // 2, dy + dh // 2

    # Self-loop: rounded cap above the node.
    if src == dst:
        start = (sx + 70, sy - _GAP)
        points = _rel_points(start, [(sx + 70, sy - 56), (sx + 170, sy - 56), (sx + 170, sy - _GAP)])
        return start, points, False, True

    same_row = sy == dy
    # Right neighbour on the same row: straight horizontal.
    if same_row and dx > sx and dx - (sx + sw) <= 200:
        start = (sx + sw + _GAP, scy)
        end = (dx - _GAP, dcy)
        return start, _rel_points(start, [end]), False, False

    # Same column, neighbour above/below: straight vertical.
    if sx == dx and abs(dy - sy) <= 300:
        below = dy > sy
        start = (scx, sy + sh + _GAP if below else sy - _GAP)
        end = (dcx, dy - _GAP if below else dy + dh + _GAP)
        return start, _rel_points(start, [end]), False, False

    # Return edge along a dedicated channel (top or bottom).
    if lane is not None:
        lane_y, entry_offset = lane
        entry_x = dx + entry_offset
        if lane_y < sy:  # channel above the main row
            start = (scx, sy - _GAP)
            end = (entry_x, dy - _GAP)
        else:  # channel below the main row
            start = (scx, sy + sh + _GAP)
            end = (entry_x, dy + dh + _GAP)
        points = _rel_points(start, [(start[0], lane_y), (entry_x, lane_y), end])
        return start, points, True, False

    # Fan-out to a below-left neighbour: down, sideways, down.
    if dy > sy and dx < sx:
        start = (sx + 60, sy + sh + _GAP)
        mid_y = (sy + sh + dy) // 2
        end = (dcx, dy - _GAP)
        points = _rel_points(start, [(start[0], mid_y), (dcx, mid_y), end])
        return start, points, True, False

    # Fan-out to an above-right neighbour: up, sideways, up.
    if dy < sy and dx > sx:
        start = (sx + sw - 50, sy - _GAP)
        mid_y = (dy + dh + sy) // 2
        end = (dcx, dy + dh + _GAP)
        points = _rel_points(start, [(start[0], mid_y), (dcx, mid_y), end])
        return start, points, True, False

    warnings.append(f"no dedicated route for edge {edge_name}; using fallback L-route")
    start = (sx + sw + _GAP, scy)
    end = (dcx, dy - _GAP if dcy >= scy else dy + dh + _GAP)
    points = _rel_points(start, [(dcx, start[1]), end])
    return start, points, True, False


def build_excalidraw_scene(graph: Any) -> tuple[dict[str, Any], list[str]]:
    """Return ``(scene_dict, warnings)`` for a compiled LangGraph graph."""
    warnings: list[str] = []
    boxes: dict[str, tuple[int, int, int, int]] = dict(_LAYOUT)

    node_ids = list(graph.nodes.keys())
    for node_id in node_ids:
        if node_id not in boxes:
            max_bottom = max(y + h for y, h in ((b[1], b[3]) for b in boxes.values()))
            count = len([n for n in boxes if n not in _LAYOUT])
            width = max(170, len(node_id) * 12 + 24)
            boxes[node_id] = (20, max_bottom + 40 + count * 100, width, 64)
            warnings.append(f"no layout for node {node_id!r}; placed in fallback stack")

    ids = list(boxes)
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            ax, ay, aw, ah = boxes[a]
            bx, by, bw, bh = boxes[b]
            if ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah:
                warnings.append(f"nodes {a!r} and {b!r} overlap in layout")

    edges = list(graph.edges)
    main_y = _LAYOUT["func_require"][1]
    top_y = min(b[1] for b in boxes.values() if b[1] < main_y)

    def edge_key(e: Any) -> tuple[str, str]:
        return (e.source, e.target)

    # Dedicated return channels, assigned deterministically by source x:
    # sources farther from the target take the outermost channel and the
    # leftmost entry point, so nested return arrows never cross.
    def _by_source_x(e: Any) -> tuple[int, str, str]:
        return (boxes[e.source][0], e.source, e.target)

    top_returns = sorted(
        (
            e
            for e in edges
            if boxes.get(e.source, (0, 0, 0, 0))[1] < main_y
            and boxes.get(e.target, (0, 0, 0, 0))[1] == main_y
            and e.target in boxes
            )
        , key=_by_source_x,
    )
    bottom_returns = sorted(
        (
            e
            for e in edges
            if boxes.get(e.source, (0, 0, 0, 0))[1] > main_y
            and boxes.get(e.target, (0, 0, 0, 0))[1] == main_y
            and e.target in boxes
            )
        , key=_by_source_x,
    )
    lanes: dict[tuple[str, str], tuple[int, int]] = {}
    for i, e in enumerate(top_returns):
        lanes[edge_key(e)] = (
            top_y - 50 - 40 * i,
            50 + 60 * (len(top_returns) - 1 - i),
        )
    for i, e in enumerate(bottom_returns):
        src = boxes[e.source]
        lanes[edge_key(e)] = (
            src[1] + src[3] + 50 + 50 * i,
            50 + 70 * (len(bottom_returns) - 1 - i),
        )
    for e in edges:
        if e.source in boxes and e.target in boxes:
            s, d = boxes[e.source], boxes[e.target]
            if s[1] == main_y and d[1] == main_y and d[0] < s[0] and e.source != e.target:
                lanes[edge_key(e)] = (main_y - 90, 40)

    builder = _Builder()
    builder.add_text("title", 20, 20, 340, 35, "rqAgent LangGraph", 28)
    for node_id in node_ids:
        builder.add_shape(node_id, boxes[node_id])

    for e in edges:
        if e.source not in boxes or e.target not in boxes:
            warnings.append(f"skipping edge {e.source!r} -> {e.target!r}: unknown node")
            continue
        src, dst = boxes[e.source], boxes[e.target]
        start, points, elbowed, rounded = _route_edge(
            src, dst, lanes.get(edge_key(e)), warnings, f"{e.source}->{e.target}"
        )
        arrow_id = f"arrow-{e.source}-to-{e.target}"
        builder.add_arrow(
            arrow_id, start, points, bool(e.conditional), elbowed, rounded
        )
        label = e.data if isinstance(e.data, str) else None
        if label in _EDGE_LABELS:
            xs = [p[0] for p in points]
            ys = [p[1] for p in points]
            mid_x = start[0] + (min(xs) + max(xs)) / 2
            mid_y = start[1] + (min(ys) + max(ys)) / 2
            builder.add_text(
                f"{arrow_id}-label", mid_x - 30, mid_y - 28, 60, 20, label, 16
            )

    builder.add_text(
        "legend", 20, 64, 340, 20, "虛線：條件邊 · 實線：直接邊", 16,
        color="#495057",
    )

    scene = {
        "type": "excalidraw",
        "version": 2,
        "source": "https://excalidraw.com",
        "elements": builder.elements,
        "appState": {"viewBackgroundColor": "#ffffff", "gridSize": None},
        "files": {},
    }
    return scene, warnings
