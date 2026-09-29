from pathlib import Path

from dotenv import load_dotenv
from agent.runner import run_graph
from agent.graph import build_graph


GRAPH_OUTPUT_DIR = Path("artifacts")
GRAPH_MERMAID_PATH = GRAPH_OUTPUT_DIR / "graph.mmd"
GRAPH_PNG_PATH = GRAPH_OUTPUT_DIR / "graph.png"


def draw_graph() -> None:
    """Write the current LangGraph as Mermaid source and a PNG image."""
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

def main():
    load_dotenv()
    draw_graph()
    print("--- starting rqagent ---")
    run_graph()
    

if __name__ == "__main__":
    main()
