# Agent 進 repo 前先讀的開發守則

這份文件是 `rqAgent` 的開發入口。開始修改前先讀完本檔與 `README.md`，並確認自己的變更符合下列結構、指令、工程慣例與完成標準。

## 專案定位

`rqAgent` 是以 LangGraph 實作的互動式需求整理 agent。它透過 Gemini LLM 蒐集功能性需求、評估完整度、產生需求草稿，並在 review 階段等待使用者決定儲存、修改、重置或提問。

核心原則：

- graph 負責流程控制；node 負責單一階段的工作；LLM 負責整理、評分與分類；tool 負責外部副作用。
- 使用者互動與 HITL（`interrupt` / `Command(resume=...)`）是目前產品流程的一部分，不要在未理解 checkpoint 行為前改成單次呼叫。
- prompt 的輸出格式是程式邏輯的契約。修改 prompt 時，必須同步檢查 parser、schema 與 routing。

## Repo layout

```text
.
├── main.py                 # 載入 .env、產生 graph 圖、啟動 agent
├── ui_server.py            # Chat UI 本機 server（標準函式庫；不修改既有程式的執行期 adapter）
├── ui/                     # Chat UI 靜態頁面（index.html / style.css / app.js，Vanilla JS）
├── prompt.py               # LLM prompt 與輸出格式要求
├── pyproject.toml          # Python 版本與 uv 依賴
├── README.md               # 使用者教學、畫面展示、專案亮點與使用限制（分工規則見依賴與文件）
├── agent/
│   ├── graph.py            # StateGraph、node、edge 與 checkpointer 組裝
│   ├── node.py             # 需求蒐集、評分、草稿、review 與 routing node
│   ├── state.py            # AgentState 與初始 state
│   ├── tools.py            # LangChain tools；目前包含 Markdown 儲存
│   ├── models.py           # Gemini LLM 與 chain 建立器
│   └── runner.py           # stream 事件、HITL resume 與 CLI 迴圈
├── excalidraw/
│   ├── __init__.py         # 公開 build_excalidraw_scene
│   └── scene.py            # LangGraph -> Excalidraw scene 建構（純函式，無 I/O）
├── models/
│   └── ReviewAction.py     # review action 的 Pydantic 結構化輸出
├── artifacts/
│   ├── graph.mmd           # 由 main.py 產生的 Mermaid graph
│   └── graph.png           # 由 main.py 嘗試產生的 graph 圖片
└── example.md              # 範例需求文件
```

新增程式碼時，請放在最接近其責任的模組；不要把 graph 組裝、LLM 呼叫、CLI input 或檔案寫入混在同一個新函式裡。若新增頂層模組或目錄，請同步更新本節（與下方「架構速覽」）；`README.md` 僅在使用者可見的操作、畫面或限制改變時依其規則同步，不要因新增模組而在 README 補上目錄結構。`.opencode/` 下的異動（工具設定、skills、agents 等）不需寫入本文件，不必同步更新本節的 repo layout。

## 架構速覽（開發者資訊）

本節集中開發者才需要的架構與流程知識（原記載於 README，依 README 規則移入本文件）。分工方式：README「專案亮點」章節只寫展示層（專案結構總覽、Graph 圖與流程、HITL 概念、可調整的方向），本節寫維護契約細節，兩者並存；變更時各同步對應的部分，不要把本節細節整段複製回 README。維護時以程式碼為準；內容與實作不符時，先以 `agent/graph.py`、`agent/state.py`、`agent/runner.py` 與 `ui_server.py` 為準並修正本節。

### Graph 流程與 routing

LLM 負責決策；graph 負責流程控制；tool 負責外部副作用。進入點 `main.py` 先 `draw_graph()` 產生圖表（見下方「Graph 圖表 artifacts」），再呼叫 `agent.runner.run_graph()`。

實際 node 名稱以 `agent/graph.py` 為準（舊文件用的 `fr` / `scoreFr` 已停用）：

```text
START → func_require ⇄ scoreFr → wrapup → review → classify_review ─┬→ prepare_save → tools → END
          ↑                │                                         ├→ improve ──────→ func_require
          └────────────────┘                                         ├→ reset ────────→ func_require
                                                                     ├→ answer ───────→ review
                                                                     └→ redirect ─→（Command goto review）
```

- `func_require`（`count_f_req_attempts`）：蒐集使用者需求敘述；`check_f_req` 以 `sampleThresholdReached` / `sampleThresholdNotReached` 決定是否送評分。
- `scoreFr`（`sum_and_score_f_req`）：LLM 評分、整理需求與產生追問建議；`f_req_completed` 以 `wrapup` / `resumeFuncReq` 決定前進草稿或回去補問。
- `wrapup`（`wrapup_generate_schema`）：產生完整需求草稿與簡短 outline。
- `review`（`review_schema_hitl`）：以 `interrupt()` 暫停等待檢視（payload 見下方 HITL）。
- `classify_review`（`classify_review_action` + `route_review_action`）：以 structured output 解析為 `ReviewAction` 後路由 `save` / `improve` / `reset` / `ask` / `redirect`；`prepare_save` 建立 `AIMessage` tool call 交給 `tools`（ToolNode）；`improve` 與 `reset` 都回到 `func_require`；`answer` 回答後回到 `review`。

### State 契約（`agent/state.py`）

`AgentState` 欄位分成四類，改名/調整必須同步 `get_new_state()`、所有讀寫 node、相關 schema 與本節速覽（不要寫回 README）：

- 需求蒐集：`req_desc`、`req_total_attempts`（預設 0）、`req_min_attempt`（預設 5）
- LLM 評估：`req_complete_score`（門檻 `req_score_threshold` 預設 8）、`llm_advice_list`、`llm_refined_schema`、`llm_advice_total`、`llm_q_total_answered`、`llm_advice_round_limit`（預設 3）
- LLM 草稿：`llm_gen_schema`、`llm_gen_short_schema`
- HITL 與 tool：`review_response`、`review_action`、`review_action_reason`、`review_decision`、`should_replay_draft`、`messages`（`add_messages`）、`save_filename`（預設 `requirements.md`）

### Streaming 與 runner

- `agent/runner.py:run_graph()` 使用 `app.stream(stream_mode=["values", "messages"], version="v2")`：`messages` 事件供 draft streaming 與 token 用量（以 node 名與 tags `draft_stream` / `usage` 判斷，如 `wrapup` / `answer` chain 的標示）、`values` 事件供最新 state 與 interrupt 偵測。
- Console 版在 interrupt 後由 `wait_for_resume()` 以 `input()` 收回覆，並攔截 `/status`（經 `app.get_state()` 回報 thread、next nodes、需求數與草稿狀態）與 `/history`（`app.get_state_history()`），其餘回覆才以 `Command(resume={"response": response})` 續跑。
- Prompt 輸出格式是程式契約：`sum_and_score_fr_prompt` 必須回傳 `score` / `advice` / `refined_fr`；review 意圖必須符合 `models/ReviewAction.py`（`action` ∈ `save_file` / `improve_draft` / `restart_draft` / `ask_question` / `redirect`，save 時可帶 `filename`）。修改 prompt、schema、parser 或 routing 時三方必須同步。

### HITL payload

`review_schema_hitl` 的 interrupt payload 穩定為 `{"kind": "schema_review", "question": ..., "outline": short_schema, "draft": schema}`；`should_replay_draft` 在首次 review 後設為 `True`，回到 review 時會重播草稿與 outline。resume 資料固定為 `{"response": ...}`，格式變更要同步 runner 與 `ui_server.py`。

### Graph 圖表 artifacts

`main.py:draw_graph()` 每次啟動會寫出四個檔案：`artifacts/graph.mmd`、`artifacts/graph.png`、`artifacts/graph.excalidraw`、`artifacts/graph-excalidraw.png`（虛線為條件邊、實線為直接邊）。

- Mermaid：`.mmd` 恆常寫出；PNG 使用 LangGraph 底層 renderer，環境無法連線時只保留 `.mmd`，可接受。
- Excalidraw：`excalidraw/scene.py` 純 Python 建構 scene 並恆常寫出 `.excalidraw`；PNG 需 Node.js／`npx -y mcp-excalidraw-server render ...`（首次執行會下載），失敗時保留 `.excalidraw` 手動轉檔即可。

### Chat UI 串接方式（`ui_server.py`，不改原碼）

- 一個 web session 對應一個 `thread_id`（`configurable.thread_id`）；所有 session 共用同一顆 `compile_app()` 與其 `InMemorySaver`，靠 `thread_id` 隔離 checkpoint。Session 只存在於該 process 記憶體，重啟即遺失（與 console 版同屬 `InMemorySaver` 限制）；瀏覽器 `localStorage` 只保存待選 session id。
- Worker thread 複刻 runner 的 stream 迴圈，把 `values` 摘要（進度/分數、has_draft 等）與 `messages`（draft delta、token usage、ToolMessage）轉成 transcript 事件，前端每秒輪詢 `GET /api/sessions/{id}`（不用 SSE，維持零額外依賴）。Session 建立時即啟動 worker 並先送 `greeting` 事件，graph 的第一個 prompt 緊接在後；使用者訊息一律是對 prompt 的回覆，不必先傳第一則訊息才啟動流程。
- `func_require` 的 `input()` 由執行期 adapter 路由：worker 先用 `ContextVar` 標記所屬 session，adapter 攔截 `builtins.input(prompt)` 並阻塞在該 session 的 inbox queue 等待網頁訊息。**不要改用 `threading.local`**：Pregel executor 在自有 thread pool 跑 node，`threading.local` 不會傳入 node thread（已驗證會落回真實 stdin 而 EOFError）；Pregel 以 `contextvars.copy_context()` 提交任務，故 `ContextVar` 可傳播。
- Review interrupt 由 worker 在主迴圈等待同一 queue 並以 `Command(resume={"response": ...})` 續跑；`/status`、`/history` 在 review 等待時攔截、不送進 graph，與 console 版一致。已結束（done）或錯誤的 session 拒絕新訊息（409），避免佇列訊息遺失；刪除 session 時以 sentinel 喚醒被阻塞的 worker。
- 已知代價（原碼不改的前提）：node 的 `print()` 仍輸出到 server 主控台、並行時交錯；畫面事件一律由 stream 事件推導。`ui_server.py` 只綁 `127.0.0.1`，無 auth，不可對外綁定。

### 後續可調整項目（歷史待辦）

- 將 `InMemorySaver` 換成 SQLite 或 PostgreSQL checkpointer，實作持久化狀態儲存。
- 為各 node 與 routing function 補上單元測試。
- 抽離 `func_require` 內的 `input()`，改以 `interrupt()` 提供蒐集階段輸入（Chat UI 目前以 adapter 佇列銜接；長期目標是徹底移除 node 內 `input()` 並同步 runner 與 UI）。
- HITL 新增 Edit 選項，直接提供使用者修改 state。
- 拆開 LLM chain 的 `invoke()` 與 streaming 介面，區分完整結果與即時 token 事件。
- 增加錯誤處理與 retry policy，觀察 checkpoint 恢復行為。

## Worktree 約定

- 建立或搬移 worktree 時，worktree 目錄必須放在主專案資料夾的同層（兄弟目錄）：主專案路徑為 `<parent>/rqAgent` 時，worktree 路徑為 `<parent>/<worktree-name>`（例如主專案位於 `~/Documents/Projects/rqAgent`，worktree 用 `~/Documents/Projects/rqAgent-feature-chat`）。
- Worktree 目錄名稱必須加上主專案名稱前綴，命名格式為 `<主專案名稱>-<用途>`：一般格式用 `rqAgent-<name>`，功能開發用 `rqAgent-feature-<topic>`（本次 Chat UI worktree 名稱為 `rqAgent-feature-chat`）。不要使用不帶前綴的名稱（例如 `witty-rocket`）。
- 不要把 worktree 建在主專案資料夾內部的子目錄，也不要建在與主專案無關的深層路徑（例如 `~/.local/share/opencode/worktree/...`）。
- 搬移或改名後須以 `git worktree list` 確認主專案與各 worktree 的路徑正確，並確認搬移沒有遺失未提交變更或未追蹤檔案。

## 開發環境與測試指令

需求環境：Python `>=3.13`，建議使用 uv 管理虛擬環境與依賴。

### 安裝與同步

```bash
uv sync
```

### 每次變更必做的快速檢查

```bash
uv run python -m compileall main.py prompt.py agent models excalidraw
git diff --check
```

目前 repo 沒有 pytest 測試套件或 CI 設定，因此不要宣稱「測試全過」；上述是現階段可自動化執行的基本驗證。

### 互動式 smoke test

需要先在 `.env` 設定 `GOOGLE_API_KEY`：

```bash
uv run python main.py
```

至少走完一次需求輸入、LLM 評分、草稿 review 與儲存流程；確認 `requirements.md` 能產生，且 `artifacts/graph.mmd` 會更新。若環境無法使用 Mermaid PNG renderer，`artifacts/graph.png` 產生失敗可以接受，但必須保留並檢查 `.mmd`。

修改 review routing、checkpoint、streaming 或 tool 時，smoke test 必須額外覆蓋：

- review 後的 `save` / `s` / `save_file` 路徑
- `improve_draft`、`restart_draft`、`ask_question` 與 `redirect` 路徑（至少以代表性輸入驗證）
- `/status` 與 `/history` 若涉及 runner 或 checkpoint

## 工程慣例

### Python 與型別

- 遵循現有的 Python 風格：4 空格縮排、雙引號只在既有檔案已採用時沿用，函式與變數使用 `snake_case`，類別使用 `PascalCase`。
- 優先補充型別註記，尤其是 `AgentState`、routing 回傳值、tool 參數與 LLM 結果；不要用未說明的 `Any` 掩蓋型別問題。
- `AgentState` 的欄位是跨 node 的契約。新增、刪除或改名欄位時，必須同步更新 `get_new_state()`、所有讀寫該欄位的 node、本守則「架構速覽」與相關 schema（不寫回 README，見下方 README 規則）。
- 保持函式單一責任；可重用的格式化或防呆邏輯放在小型 utility，不要複製到多個 node。

### Graph、LLM 與 prompt

- 新增 node 時，同步在 `agent/graph.py` 註冊 node、接上 edge、補上 routing mapping，並說明 state 變化。
- 新增 route action 時，必須同步修改 `ReviewAction` 的 `Literal`、prompt 的允許值、`route_review_action()` 與 graph mapping。
- LLM 輸出若要供程式解析，使用既有的 structured output 或明確 parser；不要依賴模糊的自然語言切割。
- Prompt 要限制在需求範圍內，避免 agent 擅自補充使用者沒有提出的需求。修改 prompt 時，保留既有輸出格式要求，並檢查中文標籤與 parser 是否一致。
- 不要在 module import 時不必要地建立 LLM 或發出網路請求；沿用 lazy initialization，讓編譯檢查與非 LLM 的工具能在沒有 API key 時執行。

### 互動、狀態與副作用

- `interrupt()` 的 payload 必須穩定且包含足夠資訊讓 runner 顯示 review；resume 的資料格式變更要同步更新 `wait_for_resume()`。
- 會改變 state 的 node 要明確回傳更新後的 state，並避免無意間清除尚未處理的欄位。
- 檔案寫入集中在 tool 或明確的輸出函式；不要在 prompt、純 routing 函式或 import 階段寫檔。
- 不要提交 `.env`、API key、token 或其他機密。產生的 `requirements.md`、graph artifacts 若只是本地驗證結果，提交前先確認是否應納入 diff。
- 變更既有使用者輸入流程時，說明向後相容性；CLI 的互動提示與特殊指令（`/status`、`/history`）不可無故改名。

### 依賴與文件

- 新增依賴先確認 `pyproject.toml` 是否真的需要，並以 `uv sync` 更新 lock 狀態；不要手動修改 `.venv`。
- **README 撰寫規則（合併自專案慣例）**：README 提供**使用者須知**與**專案亮點展示**的內容，包含應用教學（安裝、啟動與操作步驟）、畫面展示（截圖）、使用限制與注意事項，以及「專案亮點」章節（專案結構總覽、Graph、HITL / Interrupt / Resume、可調整的項目等導覽性內容，說明 what / why）。若行為或限制改變而影響使用者操作或亮點內容，README 與本守則在同一個變更中一起更新，確保教學、畫面與亮點和實作一致。
- 禁止把下列維護細節寫入 README（「專案亮點」只寫展示層）：state 欄位契約、node / routing 與 streaming 的實作細節、HITL payload / resume 資料契約、Chat UI adapter 等串接方式、開發與測試指令（含 smoke test），以及 `.opencode/`、skills、agents 設定、工具指令等僅供 AI coding agent 參考的內容。這些一律寫入本守則（見「架構速覽」；`.opencode/` 依本文件既有規則也不需登錄於 repo layout）。
- 避免與需求無關的大型重構、格式化整個檔案或改動 prompt 文案；小而可驗證的 diff 優先。

## 完成標準（Definition of Done）

一項變更只有在以下條件都滿足時才算完成：

1. 需求已落在正確的模組，且沒有把不相關的重構或產物混入 diff。
2. 若涉及 state、route、prompt、schema、tool 或 graph，所有相關契約與引用都已同步更新。
3. `uv run python -m compileall main.py prompt.py agent models excalidraw` 成功。
4. `git diff --check` 沒有 whitespace error。
5. 若有可用 API key，已完成相應的互動式 smoke test；若無法執行，交付時要明確記錄原因與未驗證範圍。
6. README 或本守則中受影響的內容已更新：README 同步範圍以使用者教學、畫面展示、限制與「專案亮點」展示內容為限（結構、Graph、HITL、可調整項目有變更時同步亮點章節，但不寫維護契約細節）；開發指令與契約細節的變更只寫本守則（`.opencode/` 下的異動不需寫入本守則）。
7. 變更不包含機密資料，且 git diff 能清楚說明每個檔案為何被修改。

交付時請簡短回報：修改內容、執行過的檢查、未能執行的檢查與原因，以及任何需要人工確認的行為（例如 LLM 回覆品質或 Mermaid renderer）。

