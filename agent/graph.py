from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import StateGraph, START, END
from langgraph.prebuilt import ToolNode

from agent.state import AgentState
from agent.tools import tools
from agent.node import (
    count_f_req_attempts,
    check_f_req,
    sum_and_score_f_req,
    f_req_completed,
    wrapup_generate_schema,
    review_schema_hitl,
    classify_review_action,
    route_review_action,
    improve_schema_description,
    reset_state,
    answer_draft_q,
    prepare_save_tool_call,
    redirect_to_review,
)

def build_graph():
    graph = StateGraph(AgentState)
    graph.add_node("func_require", count_f_req_attempts)
    graph.add_node("scoreFr", sum_and_score_f_req)
    graph.add_node("wrapup", wrapup_generate_schema)
    graph.add_node("review", review_schema_hitl)
    graph.add_node("classify_review", classify_review_action)
    graph.add_node("improve", improve_schema_description)
    graph.add_node("reset", reset_state)
    graph.add_node("answer", answer_draft_q)
    graph.add_node("prepare_save", prepare_save_tool_call)
    graph.add_node("redirect", redirect_to_review)

    # tool node會查看最新的 AIMessage
    tool_node = ToolNode(tools=tools)
    graph.add_node("tools", tool_node)

    graph.add_edge(START, "func_require")
    graph.add_conditional_edges(
        "func_require",
        check_f_req,
        {
            "sampleThresholdReached": "scoreFr",
            "sampleThresholdNotReached": "func_require"
        }
    )
    graph.add_conditional_edges(
        "scoreFr",
        f_req_completed,
        {
            "wrapup": "wrapup",
            "resumeFuncReq": "func_require"
        }
    )
    graph.add_edge("wrapup", "review")
    graph.add_edge("review", "classify_review")
    graph.add_conditional_edges(
        "classify_review",
        route_review_action,
        {
            "save": "prepare_save",
            "improve": "improve",
            "reset": "reset",
            "ask": "answer",
            "redirect": "redirect"
        }
    )
    graph.add_edge("prepare_save", "tools")
    graph.add_edge("tools", END)
    graph.add_edge("improve", "func_require")
    graph.add_edge("reset", "func_require")
    graph.add_edge("answer", "review")

    return graph

def compile_app():
    checkpointer = InMemorySaver()
    return build_graph().compile(checkpointer=checkpointer)