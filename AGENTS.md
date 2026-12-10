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
├── prompt.py               # LLM prompt 與輸出格式要求
├── pyproject.toml          # Python 版本與 uv 依賴
├── README.md               # 使用方式、流程說明與目前限制
├── agent/
│   ├── graph.py            # StateGraph、node、edge 與 checkpointer 組裝
│   ├── excalidraw.py       # LangGraph -> Excalidraw scene 建構（純函式，無 I/O）
│   ├── node.py             # 需求蒐集、評分、草稿、review 與 routing node
│   ├── state.py            # AgentState 與初始 state
│   ├── tools.py            # LangChain tools；目前包含 Markdown 儲存
│   ├── models.py           # Gemini LLM 與 chain 建立器
│   └── runner.py           # stream 事件、HITL resume 與 CLI 迴圈
├── models/
│   └── ReviewAction.py     # review action 的 Pydantic 結構化輸出
├── artifacts/
│   ├── graph.mmd           # 由 main.py 產生的 Mermaid graph
│   └── graph.png           # 由 main.py 嘗試產生的 graph 圖片
└── example.md              # 範例需求文件
```

新增程式碼時，請放在最接近其責任的模組；不要把 graph 組裝、LLM 呼叫、CLI input 或檔案寫入混在同一個新函式裡。若新增頂層模組或目錄，請同步更新 `README.md` 與本節；但 `.opencode/` 下的異動（工具設定、skills、agents 等）不需寫入本文件，不必同步更新本節的 repo layout。

## 開發環境與測試指令

需求環境：Python `>=3.13`，建議使用 uv 管理虛擬環境與依賴。

### 安裝與同步

```bash
uv sync
```

### 每次變更必做的快速檢查

```bash
uv run python -m compileall main.py prompt.py agent models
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
- `AgentState` 的欄位是跨 node 的契約。新增、刪除或改名欄位時，必須同步更新 `get_new_state()`、所有讀寫該欄位的 node、README 與相關 schema。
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
- README 的執行方式、流程圖、目錄結構與實作必須保持一致。若行為或限制改變，文件同一個變更一起更新。
- README 只記載專案本身與人類使用者的資訊：不要把 `.opencode/`、skills、agents 設定、工具指令或其他僅供 AI coding agent 參考的內容寫入 README（包含專案結構與圖表生成說明）；agent 專用資訊寫入本文件即可，且 `.opencode/` 依本文件既有規則不需登錄於 repo layout。
- 避免與需求無關的大型重構、格式化整個檔案或改動 prompt 文案；小而可驗證的 diff 優先。

## 完成標準（Definition of Done）

一項變更只有在以下條件都滿足時才算完成：

1. 需求已落在正確的模組，且沒有把不相關的重構或產物混入 diff。
2. 若涉及 state、route、prompt、schema、tool 或 graph，所有相關契約與引用都已同步更新。
3. `uv run python -m compileall main.py prompt.py agent models` 成功。
4. `git diff --check` 沒有 whitespace error。
5. 若有可用 API key，已完成相應的互動式 smoke test；若無法執行，交付時要明確記錄原因與未驗證範圍。
6. README 或本守則中受影響的指令、目錄、流程說明已更新（`.opencode/` 下的異動不需寫入本守則，agent 專用內容不需寫入 README）。
7. 變更不包含機密資料，且 git diff 能清楚說明每個檔案為何被修改。

交付時請簡短回報：修改內容、執行過的檢查、未能執行的檢查與原因，以及任何需要人工確認的行為（例如 LLM 回覆品質或 Mermaid renderer）。

