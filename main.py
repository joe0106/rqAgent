import json
import subprocess
from pathlib import Path

from dotenv import load_dotenv
from agent.runner import run_graph
from agent.graph import build_graph
from agent.excalidraw import build_excalidraw_scene


GRAPH_OUTPUT_DIR = Path("artifacts")
GRAPH_MERMAID_PATH = GRAPH_OUTPUT_DIR / "graph.mmd"
GRAPH_PNG_PATH = GRAPH_OUTPUT_DIR / "graph.png"
GRAPH_EXCALIDRAW_PATH = GRAPH_OUTPUT_DIR / "graph.excalidraw"
GRAPH_EXCALIDRAW_PNG_PATH = GRAPH_OUTPUT_DIR / "graph-excalidraw.png"


def _draw_excalidraw_png() -> None:
    """Render the Excalidraw scene offline; the .excalidraw source is kept."""
    cmd = [
        "npx",
        "-y",
        "mcp-excalidraw-server@2.2.0",
        "render",
        str(GRAPH_EXCALIDRAW_PATH),
        "--out",
        str(GRAPH_EXCALIDRAW_PNG_PATH),
    ]
    print("--- rendering graph Excalidraw PNG (first run may download the renderer) ---")
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=180, check=False
        )
    except FileNotFoundError:
        print("--- warning: unable to render graph Excalidraw PNG: npx not found (install Node.js) ---")
        return
    except subprocess.TimeoutExpired:
        print("--- warning: unable to render graph Excalidraw PNG: renderer timed out ---")
        return
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        print(
            "--- warning: unable to render graph Excalidraw PNG: "
            f"{detail[-1] if detail else 'unknown error'} ---"
        )
        return
    print(f"--- graph Excalidraw PNG written to {GRAPH_EXCALIDRAW_PNG_PATH} ---")


def draw_graph() -> None:
    """Write the current LangGraph as Mermaid and Excalidraw diagrams."""
    GRAPH_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    # Compiling without a checkpointer is enough for visualization.
    app = build_graph().compile()
    graph = app.get_graph()
    GRAPH_MERMAID_PATH.write_text(graph.draw_mermaid(), encoding="utf-8")
    print(f"--- graph Mermaid source written to {GRAPH_MERMAID_PATH} ---")

    try:
        graph.draw_mermaid_png(output_file_path=str(GRAPH_PNG_PATH))
    except Exception as exc:
        # The source remains useful when the PNG renderer or network is unavailable.
        print(f"--- warning: unable to render graph PNG: {exc} ---")
    else:
        print(f"--- graph PNG written to {GRAPH_PNG_PATH} ---")

    scene, warnings = build_excalidraw_scene(graph)
    GRAPH_EXCALIDRAW_PATH.write_text(
        json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"--- graph Excalidraw source written to {GRAPH_EXCALIDRAW_PATH} ---")
    for warning in warnings:
        print(f"--- warning: excalidraw layout: {warning} ---")
    _draw_excalidraw_png()

def main():
    load_dotenv()
    draw_graph()
    print("--- starting rqagent ---")
    run_graph()
    

if __name__ == "__main__":
    main()
