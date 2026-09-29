from uuid import uuid4
from langgraph.types import Command
from agent.state import get_new_state
from agent.graph import compile_app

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

def run_graph():
    config = create_config()
    state = get_new_state()
    app = compile_app()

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