from uuid import uuid4
from typing import List, Literal

from langchain_core.messages import AIMessage
from langchain_core.output_parsers import JsonOutputParser
from langgraph.types import interrupt, Command

from agent.models import build_chain, build_structured_output_chain, create_base_llm
from agent.state import AgentState, get_new_state
from models.ReviewAction import ReviewAction

from prompt import (
    sum_and_score_fr_prompt,
    generate_schema_prompt,
    generate_schema_prompt_outline,
    analyze_user_desired_next_step,
    answer_draft_question
)

base_llm = None


def _get_base_llm():
    """Create the LLM only when an LLM-backed node actually runs."""
    global base_llm
    if base_llm is None:
        base_llm = create_base_llm()
    return base_llm

# utility
def _format_context(context: List[str]):
    """combine user's functional requirements into a formatted string"""
    format_context = "\n\n".join([
        f"Requirements {index + 1}:\n{content}"
        for index, content in enumerate(context)
    ])
    return format_context

def _append_prompt_message(
    state: AgentState,
    content: str,
    prompt_kind: Literal["llm_question", "functional_requirement"],
    prompt_title: str,
    attempt: int,
    min_attempt: int,
    llm_advice_round_limit: int | None = None,
):
    """把 AI 提問存成 AIMessage，讓 chat UI 以訊息泡泡呈現；console 仍用 input() 提示。"""
    additional_kwargs = {
        "prompt_kind": prompt_kind,
        "prompt_title": prompt_title,
        "attempt": attempt,
        "min_attempt": min_attempt,
    }
    if llm_advice_round_limit is not None:
        additional_kwargs["llm_advice_round_limit"] = llm_advice_round_limit
    messages = state.get("messages") or []
    messages.append(AIMessage(content=content, additional_kwargs=additional_kwargs))
    state["messages"] = messages

# Requirement collection
def count_f_req_attempts(state: AgentState) -> AgentState:
    """功能性需求的敘述次數計算"""
    min_f_req = state["req_min_attempt"]
    att_f_req = state["req_total_attempts"]
    llm_advice = state["llm_advice_list"]
    llm_round_limit = state["llm_advice_round_limit"]

    if llm_advice:
        adv = llm_advice[0]
        _append_prompt_message(
            state,
            content=adv,
            prompt_kind="llm_question",
            prompt_title="請回覆LLM對需求的疑問",
            attempt=att_f_req + 1,
            min_attempt=min_f_req,
            llm_advice_round_limit=llm_round_limit,
        )
        f_req_input = input(f"請回覆LLM對需求的疑問(LLM剩餘回合:{llm_round_limit}) - {att_f_req + 1}/{min_f_req} - {adv}: \n答覆: ")
        state["llm_q_total_answered"] += 1
        state["req_total_attempts"] += 1
        state["req_desc"].append(f"{adv}: {f_req_input}")
        state["llm_advice_list"] = llm_advice[1:]
    else:
        if att_f_req < min_f_req:
            _append_prompt_message(
                state,
                content="請敘述功能性需求",
                prompt_kind="functional_requirement",
                prompt_title="請敘述功能性需求",
                attempt=att_f_req + 1,
                min_attempt=min_f_req,
            )
            f_req_input = input(f"請敘述功能性需求 - {att_f_req + 1}/{min_f_req}: \n輸入: ")
            state["req_desc"].append(f_req_input)
            state["req_total_attempts"] += 1

    return state

def check_f_req(state: AgentState):
    """檢查功能性需求的敘述是否到達「次數」最低標準"""
    f_req_records = len(state["req_desc"])
    min_f_req = state["req_min_attempt"]
    llm_advice_aswrd = state["llm_q_total_answered"]
    llm_advice_count = state["llm_advice_total"]
    if f_req_records >= min_f_req and llm_advice_aswrd >= llm_advice_count:
        return "sampleThresholdReached"
    else:
        return "sampleThresholdNotReached"

def sum_and_score_f_req(state: AgentState) -> AgentState:
    """
    針對功能性需求的敘述是否足夠，LLM給予評分。若評分不到門檻則增加f_req_attempt_min
    """
    threshold = state["req_score_threshold"]
    req = state["req_desc"]
    # invoke model to get f_req_completeness score and advices about the functional requirements
    chain = build_chain(sum_and_score_fr_prompt, _get_base_llm()) | JsonOutputParser()
    
    print("--- invoking LLM for summary, completeness score and requirement refine... ---")
    response = chain.invoke({
        "functional_requirements": _format_context(req)
    })

    # score
    score = response["score"]
    state["req_complete_score"] = score
    # advice
    advice = response["advice"]
    advice_count = len(advice)
    state["llm_advice_list"] = advice
    state["llm_advice_total"] += advice_count
    # accumulate refined fr
    state["llm_refined_schema"] += response["refined_fr"]

    if advice:
        state["llm_advice_round_limit"] -= 1
        state["llm_advice_list"] = advice

    # 功能性需求完成度不到門檻，故增加f_req_attempt_min
    if score <= threshold:
        state["req_min_attempt"] += advice_count

    return state

def f_req_completed(state: AgentState):
    """檢查功能性需求的分數是否通過門檻、是否還有llm建議、llm是否還能追加問題"""
    print("--- scoring requirement completeness... ---")
    llm_adv = state["llm_advice_list"]
    llm_adv_round_left = state["llm_advice_round_limit"]
    score = state["req_complete_score"]
    threshold = state["req_score_threshold"]
    llm_advice_aswrd = state["llm_q_total_answered"]
    llm_advice_count = state["llm_advice_total"]
    # 若分數高於門檻 或
    # llm沒有其他建議 或 llm回合數用盡 或 user回答數>=LLM問題數
    if score > threshold or \
        (not llm_adv or llm_adv_round_left <= 0 or \
            (llm_advice_count > 0 and llm_advice_aswrd >= llm_advice_count)):
        print(f"分數: {score}/{threshold}，或LLM建議回合已達上限")
        return "wrapup"
    else:
        print(f"分數: {score}/{threshold}")
        return "resumeFuncReq"

# Draft generation
def wrapup_generate_schema(state: AgentState) -> AgentState:
    remastered_requirements = "\n".join(state["llm_refined_schema"]) + "\n"
    # invoke llm get schema
    print("--- generating requirement draft... ---")
    chain = build_chain(generate_schema_prompt, _get_base_llm()).with_config(tags = ["draft_stream", "usage"])
    llm_gen_schema = chain.invoke({
        "requirements": remastered_requirements
    })
    state["llm_gen_schema"] = llm_gen_schema.text

    # invoke llm create outline of schema
    print("--- generating schema outline... ---")
    chain = build_chain(generate_schema_prompt_outline, _get_base_llm()).with_config(tags = ["draft_stream", "usage"])
    short_schema = chain.invoke({
        "schema": llm_gen_schema.text
    })
    state["llm_gen_short_schema"] = short_schema.text

    return state

# Review / HITL
def review_schema_hitl(state: AgentState) -> AgentState:
    schema = state["llm_gen_schema"]
    short_schema = state["llm_gen_short_schema"]
    should_replay_draft = state["should_replay_draft"]
    if should_replay_draft:
        print(f"--- replay requirement draft... ---\n{schema}")
        print(f"--- replay schema outline... ---\n{short_schema}")
    state["should_replay_draft"] = True
    # HITL
    review = interrupt({
        "kind": "schema_review",
        "question": "--- 回應「存檔」/「s」/「save」來存檔，或是執行其他動作 ---",
        "outline": short_schema,
        "draft": schema 
    })
    state["review_response"] = review.get("response")

    return state
        
def classify_review_action(state: AgentState) -> AgentState:
    chain = build_structured_output_chain(analyze_user_desired_next_step, _get_base_llm()).with_config(tags = ["usage"])
    user_decision: ReviewAction = chain.invoke({
        "draft": state["llm_gen_schema"],
        "user_response": state["review_response"]
    })
    state["review_decision"] = user_decision
    state["review_action"] = user_decision.action
    state["review_action_reason"] = user_decision.reason
    return state

def route_review_action(state: AgentState):
    review_action = state["review_action"]
    # if action is save, " and review_response[-1]" -> tool call must be true
    return {
        "save_file": "save",
        "improve_draft": "improve",
        "restart_draft": "reset",
        "ask_question": "ask",
        "redirect": "redirect",
    }[review_action]

def answer_draft_q(state: AgentState):
    """使用者檢視LLM的草稿後提出的問題答覆；解答以 AIMessage 存入 messages，
    並以 draft_stream 標籤讓 runner / ui_server 能經 messages stream 顯示。"""
    print("--- 正在呼叫LLM解答你的問題... ---")

    review_decision = state["review_decision"]
    chain = build_chain(answer_draft_question, _get_base_llm()).with_config(tags = ["draft_stream", "usage"])
    llm_response = chain.invoke({
        "user_question": review_decision.question or state["review_response"],
        "schema": state["llm_gen_schema"]
    })
    return {
        "messages": [
            AIMessage(
                content=llm_response.text,
                additional_kwargs={"prompt_kind": "draft_answer"},
            )
        ],
        "review_action": None,
        "review_decision": None,
    }

# Tool call
def prepare_save_tool_call(state: AgentState):
    """
    AIMessage呼叫tool。不直接回傳message, 回傳state部分更新
    """
    review_decision = state["review_decision"]
    content = state["llm_gen_schema"].strip()

    if not content:
        raise ValueError("目前沒有可儲存的需求草稿")

    # use filename responded explicitly by llm or use default
    filename = review_decision.filename or state["save_filename"]
    tool_call = {
        "name": "save", # 工具名稱，對應給ToolNode
        "args": { # 必須符合參數名稱
            "md_content": content,
            "filename": filename,
        },
        "id": str(uuid4()), # tool call唯一識別碼
        "type": "tool_call",
    }
    return {
        "messages": [
            AIMessage(
                content="", # tool_call時content為空
                tool_calls=[tool_call]
            )
        ]
    }

# State transition
def redirect_to_review(state: AgentState) -> Command[Literal["review"]]:
    """redirect to review stage because cannot process user action"""
    print("--- 無法判斷使用者意圖，即將回到review... ---")
    print(f"LLM cannot determine user intention: {state["review_action_reason"]}")
    return Command(goto="review")

def improve_schema_description(state: AgentState) -> Command[Literal["func_require"]]:
    """reset score and extend req_min_attempt to enable requirement input"""
    print("--- 準備回到需求優化階段... ---")
    return Command(
        goto="func_require",
        update={
            "req_min_attempt": state["req_min_attempt"] + 3,
            "llm_advice_round_limit": 3,
            "req_complete_score": 0,
        }
    )

def reset_state(state: AgentState) -> AgentState:
    """重置state，需求的敘述重新開始進行"""
    print("--- 正在重置需求記憶，準備重新敘述需求... ---")
    state = get_new_state()
    return state
