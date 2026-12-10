# rqAgent

rqAgent(Requirement Agent)是一個實驗性的專案，其目標是讓使用者和LLM做簡短的對答，對於企業內部系統有什麼需求，LLM再將需求細節總結，產出一份正式的需求說明文件。
本專案的目的是利用LangGraph，探索agent開發框架的細節並且為agent安排階段性的處理流程。
以下為實作的項目：

- state 如何在不同 node 之間傳遞與累積
- graph 如何代表 Agent 的階段性決策流程
- 讓LLM 參與需求評分、草稿生成與使用者意圖判斷
- structured output 將 LLM 回傳解析成可路由的資料
- conditional edge 實作分支與循環
- Agent 執行 tool call 
- 利用 `interrupt` 與 `Command(resume=...)` 安排HITL(Human In The Loop)
- `InMemorySaver` 與 `thread_id` 保存 graph state
- `stream()` 將 LLM 的回覆串流至console

## Graph

目前的 graph 如下（Excalidraw 圖）：

![rqAgent LangGraph](artifacts/graph-excalidraw.png)

也可以查看 [Mermaid 原始碼](artifacts/graph.mmd)、[Mermaid 圖](artifacts/graph.png)，或在 excalidraw.com 開啟編輯 [Excalidraw 原始檔](artifacts/graph.excalidraw)。

程式啟動時會由 `main.py` 自動重新產生這四個檔案：

```text
artifacts/graph-excalidraw.png
artifacts/graph.excalidraw
artifacts/graph.png
artifacts/graph.mmd
```

兩種圖表生成方式並存且互不影響：Mermaid PNG 使用 LangGraph 底層的 Mermaid renderer，如果環境無法連線到 renderer，仍會保留 `.mmd` 原始碼；Excalidraw 原始檔由 `agent/excalidraw.py` 純 Python 產生（恆常寫出），PNG 則需 Node.js／`npx` 呼叫 `mcp-excalidraw-server` 離線轉檔（首次執行會下載），無法使用時仍會保留 `.excalidraw`，可手動以 `npx -y mcp-excalidraw-server render artifacts/graph.excalidraw --out artifacts/graph-excalidraw.png` 轉檔。虛線為條件邊、實線為直接邊。

## 程式執行

建立 `.env`，設定 Gemini API key：

```env
GOOGLE_API_KEY=your_api_key
```

```bash
# 套件同步
uv sync
# 啟動
uv run python main.py
```

如果使用既有 virtual environment，也可以執行：

```bash
./.venv/bin/python main.py
```

## 專案結構

```text
.
├── main.py                 # 載入環境、產生 graph 圖表、啟動 runner
├── prompt.py               # 各個 LLM node 使用的 prompt
├── agent/
│   ├── graph.py            # StateGraph、node 與 edge 的組裝
│   ├── excalidraw.py       # 由 graph 結構產生 Excalidraw 場景（純建構）
│   ├── node.py             # 各階段的 node 實作
│   ├── state.py            # AgentState 與初始 state
│   ├── tools.py            # 定義 Tools
│   ├── models.py           # LLM 設定
│   └── runner.py           # stream、HITL resume 與 CLI 主迴圈
├── models/
│   └── ReviewAction.py     # interrupt階段使用者回覆的結構化資料
└── .opencode/
    └── skills/
        └── excalidraw-skill/  # project-level OpenCode skill（SKILL.md + references/）
```

## Graph 流程

Node將agent的工作拆分，每個Node都負責一個工作，透過Edge互相連結。
Agent 透過 graph 控制流程，而不是單純透過單一的大型 prompt 或無限迴圈完成。
目前的主要流程是：

1. `fr` 蒐集使用者的功能性需求。
2. `scoreFr` 呼叫 LLM，評估需求完整度、整理需求，並產生追問建議。
3. `fr` 與 `scoreFr` 之間形成循環，直到需求達到條件。
4. `wrapup` 產生完整需求草稿與簡短 outline。
5. `review` 暫停流程(interrupt)，等待使用者檢視草稿。
6. `classify_review` 將使用者回覆解析成下一步 action。
7. 根據 action 前往儲存、改善、重置、回答問題或重新回到 review。

## State 與 node

LLM負責決策；graph負責流程控制；tool負責執行外部動作。

`agent/state.py` 定義 `AgentState`，目前包含幾類資料：

- 需求蒐集：`req_desc`、`req_total_attempts`、`req_min_attempt`
- LLM評估：`req_complete_score`、`llm_advice_list`、`llm_refined_schema`
- LLM產生的草稿：`llm_gen_schema`、`llm_gen_short_schema`
- HITL使用者的回覆和抉擇：`review_response`、`review_action`、`review_decision`
- Tool使用以及AIMessage的傳遞：`messages`、`save_filename`

各 node 透過讀取與更新 state 協作：

- `count_f_req_attempts`：取得使用者輸入並累積需求
- `sum_and_score_f_req`：呼叫 LLM 評分與整理需求
- `wrapup_generate_schema`：呼叫 LLM 產生完整草稿與大綱
- `review_schema_hitl`：把流程交給使用者，等待下一步的操作
- `classify_review_action`：把自然語言回覆轉換成結構化 action
- `prepare_save_tool_call`：建立 `AIMessage` 的 tool call
- `reset_state`：重新建立初始 state

## Streaming 與主迴圈

`agent/runner.py` 使用：

```python
app.stream(
    stream_input,
    config,
    stream_mode=["values", "messages"],
    version="v2",
)
```

主迴圈會分別處理兩種事件：

- `messages`：讀取 LLM message、依照 tags 顯示 draft streaming 與 token 使用量
- `values`：取得最新 state，並偵測是否出現 interrupt

`wrapup` 與 `answer` chain 使用 tags 標示用途，例如 `draft_stream` 與 `usage`，讓 runner 可以決定哪些 message 要即時輸出、哪些 message 要顯示 token 使用量。

這使得 graph 執行不再是「全部完成後才拿到結果」，而是能在 node 執行與 LLM 回傳的過程中把資訊傳給使用者。

## HITL、Interrupt 與 Resume

`review_schema_hitl` 使用：

```python
review = interrupt({
    "kind": "schema_review",
    "question": "...",
    "outline": short_schema,
    "draft": schema,
})
```

當 graph 執行到 `interrupt()` 時，LangGraph 會保存目前的執行狀態，runner 可以取得 interrupt payload 並顯示給使用者。

使用者回答後，主迴圈使用 `Command(resume)` 繼續執行，進入`classify_review`後，再決定後續要儲存、改善、重置或回答問題。：

```python
Command(resume={"response": response})
```

## 可調整的項目

- 將 `InMemorySaver` 換成 SQLite 或 PostgreSQL checkpointer，實作真正意義上的狀態儲存。
- 為各個 node 與 routing function 補上單元測試。
- 將 node 中的 `input()` 抽離，讓 HITL 改由 API、Web UI 或事件佇列提供輸入。
- HITL 新增 Edit 選項直接提供使用者修改 state
- 將 LLM chain 的 `invoke()` 與 streaming 介面進一步拆開，區分完整結果與即時 token 事件。
- 增加錯誤處理與 retry policy，觀察失敗時 checkpoint 如何協助恢復。
