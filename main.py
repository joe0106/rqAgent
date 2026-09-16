from typing import TypedDict, List, Literal
from langgraph.graph import StateGraph, START, END
from langgraph.prebuilt import ToolNode
from langgraph.types import interrupt, Command
from langchain_core.messages import HumanMessage
from langchain_core.tools import tool
from langchain_core.prompts import PromptTemplate
from langchain_core.output_parsers import JsonOutputParser
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.checkpoint.memory import InMemorySaver
from prompt import (
    sum_and_score_fr_prompt,
    generate_schema_prompt,
    generate_schema_prompt_outline
)
from dotenv import load_dotenv

load_dotenv()

class AgentState(TypedDict):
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
    # LLM的建議問題，目前回合回答了幾個
    llm_q_cur_answered: int
    # LLM的建議問題，目前的回合有幾個問題
    llm_q_cur_count: int
    # LLM的建議環節，最多幾個回合
    llm_advice_round_limit: int

    # LLM refined system schema
    llm_refined_schema: List[str]
    # LLM generated schema
    llm_gen_schema: str
    # LLM generated short schema
    llm_gen_short_schema: str

@tool
def save(state: AgentState, filename: str) -> str:
    """將目前的email草稿存至一個markdownfile中並且結束流程

    Args:
        filename: 儲存檔名
    """
    remastered_requirements = "\n".join(state["llm_refined_schema"]) + "\n"
    if not filename.endswith('.md'):
        filename = f"{filename}.md"

    try:
        with open(filename, 'w') as file:
            file.write(remastered_requirements)
        print(f"需求內容email草稿已經存檔至: {filename}")
        return f"需求內容email草稿已成功存檔至 '{filename}' 中"
    except Exception as e:
        return f"檔案存檔失敗: {str(e)}"
    
tools = [save]

llm = ChatGoogleGenerativeAI(
    #model="gemini-3.5-flash",
    model="gemini-3.1-flash-lite",
    temperature=1.0,
    max_output_tokens=5000,
).bind_tools(tools=tools)

def _format_context(context: List[str]):
    """combine user's functional requirements into a formatted string"""
    format_context = "\n\n".join([
        f"Requirements {index + 1}:\n{content}"
        for index, content in enumerate(context)
    ])
    return format_context

def _build_chain(prompt: str, streaming: bool = False):
    prompt = PromptTemplate.from_template(prompt)
    return prompt | llm

def count_f_req_attempts(state: AgentState) -> AgentState:
    """功能性需求的敘述次數計算"""
    min_f_req = state["req_min_attempt"]
    att_f_req = state["req_total_attempts"]
    llm_advice = state["llm_advice_list"]
    cur_advice_count = state["llm_q_cur_count"]
    cur_advice_ansd = state["llm_q_cur_answered"]

    if llm_advice:
        print(f"LLM的問題 - {cur_advice_ansd + 1}/{cur_advice_count}")
        adv = llm_advice.pop()
        f_req_input = input(f"{adv}: ")
        state["llm_q_total_answered"] += 1
        state["llm_q_cur_answered"] += 1
        state["req_desc"].append(f"{adv}: {f_req_input}")
    else:
        if att_f_req < min_f_req:
            f_req_input = input(f"請敘述功能性需求 - {att_f_req + 1}/{min_f_req}: ")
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
    state["llm_q_cur_count"] = advice_count
    state["llm_q_cur_answered"] = 0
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
    llm_adv = state["llm_advice_list"]
    llm_adv_round_left = state["llm_advice_round_limit"]
    score = state["req_complete_score"]
    threshold = state["req_score_threshold"]
    llm_advice_aswrd = state["llm_q_total_answered"]
    llm_advice_count = state["llm_advice_total"]

    if score > threshold or \
        (not llm_adv or llm_adv_round_left <= 0 or \
            (llm_advice_count > 0 and llm_advice_aswrd >= llm_advice_count)):
        return "wrapup"
    else:
        print(f"--- requirement completeness score: {score} / {threshold} ---")
        return "resumeFuncReq"

# Wrapup and finalize
def wrapup_generate_schema(state: AgentState) -> AgentState:
    remastered_requirements = "\n".join(state["llm_refined_schema"]) + "\n"
    # invoke llm get schema
    chain = _build_chain(generate_schema_prompt)
    llm_gen_schema = chain.invoke({
        "requirements": remastered_requirements
    })
    state["llm_gen_schema"] = llm_gen_schema.text

    # invoke llm create outline of schema
    chain = _build_chain(generate_schema_prompt_outline)
    print("--- invoking LLM for outline of schema... ---")
    short_schema = chain.invoke({
        "schema": llm_gen_schema.text
    })
    state["llm_gen_short_schema"] = short_schema.text

    return state

def review_schema_hitl(state: AgentState) -> Command[Literal["finalize", "fr"]]:
    short_schema = state["llm_gen_short_schema"]
    # HITL
    review = interrupt({
        "question": "--- 回答「y/yes」來詳細撰寫需求項目；回答「n/no」更詳細述敘你的需求 ---",
        "details": f"需求大綱：\n{short_schema}"
    })
    if review.get("approved") is True:
        return Command(goto="finalize")
    else:
        return Command(goto="fr")

def finalize(state: AgentState) -> AgentState:
    llm_gen_schema = state["llm_gen_schema"]
    filename = "requirements.md"
    try:
        with open(filename, 'w') as file:
            file.write(llm_gen_schema)
        print(f"詳細需求內容email草稿已經存檔至: {filename}")
    except Exception as e:
        print(f"檔案存檔失敗: {str(e)}")

    return state

def main():
    print("Hello from rqagent!")
    print("--- starting rqagent ---")
    graph = StateGraph(AgentState)
    graph.add_node("fr", count_f_req_attempts)
    graph.add_node("scoreFr", sum_and_score_f_req)
    graph.add_node("wrapup", wrapup_generate_schema)
    graph.add_node("review", review_schema_hitl)
    graph.add_node("finalize", finalize)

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
    graph.add_edge("finalize", END)

    checkpointer = InMemorySaver()
    app = graph.compile(checkpointer=checkpointer)
    config = {"configurable": {"thread_id": "1"}}

    # try stream
    # initial = app.stream_events(
    #     {
    #         "f_req_desc": [],
    #         "f_req_completeness_score": 0,
    #         "f_req_score_threshold": 7,
    #         "f_req_attempts": 0,
    #         "f_req_attempt_min": 5,
    #         "f_req_llm_advice": [],
    #         "f_req_llm_advice_limit": 3,
    #     },
    #     config=config,
    #     version="v3",
    # )
    # _ = initial.output
    # print(initial.interrupts)
    # resumed = app.stream_events(Command(resume=True), config=config, version="v3")
    # print(resumed.output["status"])

    #chunk response
    state = {
        "req_desc": [],
        "req_complete_score": 0,
        "req_score_threshold": 8,
        "req_total_attempts": 0,
        "req_min_attempt": 5,
        "llm_advice_list": [],
        "llm_advice_total": 0,
        "llm_q_total_answered": 0,
        "llm_q_cur_answered": 0,
        "llm_q_cur_count": 0,
        "llm_advice_round_limit": 3,
        "llm_refined_schema": [],
    }
    # for chunk in app.stream(state, config, stream_mode="values", version="v2", ):
    #     if chunk["type"] == "values":
    #         print(f"f_req_desc: {chunk["data"]["f_req_desc"]}")

    # invoke
    result = app.invoke(
        state,
        config,
    )

    if "__interrupt__" in result:
        interrupt_data = result["__interrupt__"][0].value

        print(interrupt_data["question"])
        print(interrupt_data["details"])

        answer = input("要實作需求大綱嗎? (y/n): ").strip().lower()
        approved = answer in ["y", "yes"]

        app.invoke(
            Command(resume={"approved": approved}),
            config=config,
        )

if __name__ == "__main__":
    main()
