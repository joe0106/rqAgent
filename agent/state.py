from typing import TypedDict, List, Literal, Annotated
from langgraph.graph.message import add_messages
from models.ReviewAction import ReviewAction

class AgentState(TypedDict):
    messages: Annotated[list, add_messages]
    # 描述
    req_desc: List[str]
    # 使用者描述完成度分數，最高10
    req_complete_score: int
    # 完成度分數門檻
    req_score_threshold: int
    # 描述嘗試次數
    req_total_attempts: int
    # 描述最少幾次
    req_min_attempt: int

    # LLM的建議問題
    llm_advice_list: List[str]
    # LLM的建議問題累積數量
    llm_advice_total: int
    # LLM的建議問題，總共回答了幾個
    llm_q_total_answered: int
    # LLM的建議環節，最多幾個回合
    llm_advice_round_limit: int

    # LLM refined system schema
    llm_refined_schema: List[str]
    # LLM generated schema
    llm_gen_schema: str | None
    # LLM generated short schema
    llm_gen_short_schema: str | None

    # user response to draft
    review_response: str | None
    # user desired action
    review_action: Literal["save", "improve", "reset", "ask"] | None
    # llm determine user action reason
    review_action_reason: str
    # user decision
    review_decision: ReviewAction | None

    # review stage
    should_replay_draft: bool
    # file name
    save_filename: str | None

def get_new_state() -> AgentState:
    return {
        "messages": [],
        "req_desc": [],
        "req_complete_score": 0,
        "req_score_threshold": 8,
        "req_total_attempts": 0,
        "req_min_attempt": 5,
        "llm_advice_list": [],
        "llm_advice_total": 0,
        "llm_q_total_answered": 0,
        "llm_advice_round_limit": 3,
        "llm_refined_schema": [],
        "llm_gen_schema": None,
        "llm_gen_short_schema": None,
        "review_response": None,
        "review_action": None,
        "review_action_reason": None,
        "review_decision": None,
        "should_replay_draft": False,
        "save_filename": "requirements.md",
    }