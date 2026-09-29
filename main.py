from typing import TypedDict, List, Literal, Annotated
from pathlib import Path
from uuid import uuid4
from dotenv import load_dotenv
from langgraph.graph import StateGraph, START, END
from langgraph.prebuilt import ToolNode
from langgraph.types import interrupt, Command
from langgraph.graph.message import add_messages
from langchain_core.tools import tool
from langchain_core.prompts import PromptTemplate
from langchain_core.messages import AIMessage
from langchain_core.output_parsers import JsonOutputParser
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.checkpoint.memory import InMemorySaver
from prompt import (
    sum_and_score_fr_prompt,
    generate_schema_prompt,
    generate_schema_prompt_outline,
    analyze_user_desired_next_step,
    answer_draft_question
)
from models.ReviewAction import ReviewAction

load_dotenv()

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

def get_new_state():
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

@tool
def save(md_content: str, filename: str) -> str:
    """將需求草稿儲存成 Markdown 檔案。"""
    path = Path(filename)
    if path.suffix.lower() != ".md":
        path = path.with_suffix(".md")
    path.write_text(md_content, encoding="utf-8")

    print(f"需求內容email草稿已成功存檔至: '{path}'")
    
tools = [save]

llm = ChatGoogleGenerativeAI(
    #model="gemini-3.5-flash",
    model="gemini-3.1-flash-lite",
    temperature=0.7,
    max_output_tokens=5000,
    model_kwargs={"stream_usage": True}
).bind_tools(tools=tools)

def _message_text(message):
    "將message中的content解析成str"
    content = getattr(message, "content", message)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                parts.append(item.get("text", ""))
        return "".join(parts)
    return str(content)

def _format_context(context: List[str]):
    """combine user's functional requirements into a formatted string"""
    format_context = "\n\n".join([
        f"Requirements {index + 1}:\n{content}"
        for index, content in enumerate(context)
    ])
    return format_context

def _build_chain(prompt: str):
    prompt = PromptTemplate.from_template(prompt)
    return prompt | llm

def _build_structured_output_chain(prompt: str):
    prompt = PromptTemplate.from_template(prompt)
    structured_llm = llm.with_structured_output(ReviewAction)
    return prompt | structured_llm

def count_f_req_attempts(state: AgentState) -> AgentState:
    """功能性需求的敘述次數計算"""
    min_f_req = state["req_min_attempt"]
    att_f_req = state["req_total_attempts"]
    llm_advice = state["llm_advice_list"]
    llm_round_limit = state["llm_advice_round_limit"]

    if llm_advice:
        adv = llm_advice[0]
        f_req_input = input(f"請回覆LLM對需求的疑問(LLM剩餘回合:{llm_round_limit}) - {att_f_req + 1}/{min_f_req} - {adv}: \n答覆: ")
        state["llm_q_total_answered"] += 1
        state["req_total_attempts"] += 1
        state["req_desc"].append(f"{adv}: {f_req_input}")
        state["llm_advice_list"] = llm_advice[1:]
    else:
        if att_f_req < min_f_req:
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
    chain = _build_chain(sum_and_score_fr_prompt) | JsonOutputParser()
    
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

# Wrapup and finalize
def wrapup_generate_schema(state: AgentState) -> AgentState:
    remastered_requirements = "\n".join(state["llm_refined_schema"]) + "\n"
    # invoke llm get schema
    print("--- generating requirement draft... ---")
    chain = _build_chain(generate_schema_prompt).with_config(tags = ["draft_stream", "usage"])
    llm_gen_schema = chain.invoke({
        "requirements": remastered_requirements
    })
    state["llm_gen_schema"] = llm_gen_schema.text

    # invoke llm create outline of schema
    print("--- generating schema outline... ---")
    chain = _build_chain(generate_schema_prompt_outline).with_config(tags = ["draft_stream", "usage"])
    short_schema = chain.invoke({
        "schema": llm_gen_schema.text
    })
    state["llm_gen_short_schema"] = short_schema.text

    return state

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
    chain = _build_structured_output_chain(analyze_user_desired_next_step).with_config(tags = ["usage"])
    user_decision: ReviewAction = chain.invoke({
        "draft": state["llm_gen_schema"],
        "user_response": state["review_response"]
    })
    state["review_decision"] = user_decision.model_dump()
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
    
def prepare_save_tool_call(state: AgentState):
    """
    AIMessage呼叫tool。不直接回傳message, 回傳state部分更新
    """
    review_decision = state["review_decision"]
    content = state["llm_gen_schema"].strip()
    # use filename responded explicitly by llm or use default
    filename = review_decision.get("filename") or state["save_filename"]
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

def redirect_to_review(state: AgentState) -> Command[Literal["review"]]:
    """redirect to review stage because cannot process user action"""
    print("--- 無法判斷使用者意圖，即將回到review... ---")
    print(f"LLM cannot determine user intention: {state["review_action_reason"]}")
    return Command(goto="review")

def improve_schema_description(state: AgentState) -> Command[Literal["fr"]]:
    """reset score and extend req_min_attempt to enable requirement input"""
    print("--- 準備回到需求優化階段... ---")
    return Command(
        goto="fr",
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

def answer_draft_q(state: AgentState) -> AgentState:
    """使用者檢視LLM的草稿後提出的問題答覆"""
    print("--- 正在呼叫LLM解答你的問題... ---")

    review_decision = state["review_decision"]
    chain = _build_chain(answer_draft_question).with_config(tags = ["usage"])
    llm_response = chain.invoke({
        "user_question": review_decision.get("question"),
        "schema": _format_context(state["llm_gen_schema"])
    })
    print(llm_response.text)
    state["review_action"] = None,
    state["review_decision"] = None
    return state

def create_config():
    return {
        "configurable": {
            "thread_id": str(uuid4())
        }
    }

def wait_for_resume(app, config) -> Command:
    while True:
        response = input("答覆: ")
        # check /status for thread status
        if response == "/status":
            snapshot = app.get_state(config)
            state = snapshot.values
            print("\n--- thread status ---")
            # thread info
            print(f"thread_id: {config["configurable"]["thread_id"]}")
            print(f"next_nodes: {snapshot.next}")
            print(f"interrupts: {len(snapshot.interrupts)}")
            # status info
            print(f"requirement_count: {len(state.get('req_desc', []))}")
            print(f"has_draft: {bool(state.get('llm_gen_schema'))}")
            print(f"last review_action: {state.get('review_action')}")
            print(f"last review_decision: {state.get('review_action')}")
            print("--- end status ---\n")
            continue

        # check /history for checkpoint history
        if response == "/history":
            print("\n--- checkpoint history ---")
            for checkpoint in app.get_state_history(config):
                checkpoint_config = checkpoint.config.get("configurable")
                if checkpoint_config.get("checkpoint_id"):
                    print(f"checkpoint_id: {checkpoint_config.get("checkpoint_id")}")
                print(f"next_nodes: {checkpoint.next}")
                print(f"created_at: {checkpoint.created_at}")
            print("--- end history ---\n")
            continue

        # user response to the interrupt question
        return Command(resume={"response": response})

def main():
    print("Hello from rqagent!")
    print("--- starting rqagent ---")
    graph = StateGraph(AgentState)
    graph.add_node("fr", count_f_req_attempts)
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

    graph.add_edge(START, "fr")
    graph.add_conditional_edges(
        "fr",
        check_f_req,
        {
            "sampleThresholdReached": "scoreFr",
            "sampleThresholdNotReached": "fr"
        }
    )
    graph.add_conditional_edges(
        "scoreFr",
        f_req_completed,
        {
            "wrapup": "wrapup",
            "resumeFuncReq": "fr"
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
    graph.add_edge("improve", "fr")
    graph.add_edge("reset", "fr")
    graph.add_edge("answer", "review")

    checkpointer = InMemorySaver()
    app = graph.compile(checkpointer=checkpointer)
    config = create_config()

    state = get_new_state()

    # app.stream until no interrupt
    stream_input = state
    while True:
        interrupted = None
        input_token, output_token = 0, 0
        for chunk in app.stream(stream_input, config, stream_mode=["values", "messages"], version="v2"):
            if chunk["type"] == "messages":
                data = chunk["data"]
                msg, metadata = data
                node = metadata.get("langgraph_node")
                tags = metadata.get("tags", [])
                if node in ["wrapup", "answer"] and "draft_stream" in tags:
                    text = _message_text(msg)
                    if text:
                        print(text, end="", flush=True)
                    if msg.response_metadata.get("finish_reason"):
                        # stream結束後的換行
                        print()

                if hasattr(msg, "usage_metadata") and msg.usage_metadata and "usage" in tags:
                    # token用量統計
                    input_token += msg.usage_metadata.get('input_tokens')
                    output_token += msg.usage_metadata.get('output_tokens')
                    if msg.response_metadata.get("finish_reason"):
                        print_msg = (
                            "--- 📊 Token 使用量統計 ---\n"
                            f"輸入 Token: {input_token}\n"
                            f"輸出 Token: {output_token}\n"
                            f"總計 Token: {input_token + output_token}\n"
                        )
                        print(print_msg)
                        input_token, output_token = 0, 0

            if chunk["type"] == "values" and chunk.get("interrupts"):
                interrupted = chunk["interrupts"][0].value
                if interrupted.get("kind") == "schema_review":
                    if interrupted.get("question"):
                        print(interrupted["question"])
        if interrupted is None:
            break

        stream_input = wait_for_resume(app, config)

if __name__ == "__main__":
    main()
