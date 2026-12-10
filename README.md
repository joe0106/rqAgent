# rqAgent

rqAgent 是一個互動式需求整理助手：你用簡短的對答向 LLM 描述想要的系統需求，LLM 會評估描述是否足夠、適時追問，最後整理成一份正式的需求說明草稿，由你檢視後存檔。

你可以用兩種方式操作，流程內容相同：

- **主控台（console）**：在本機終端機以對話方式進行。
- **網頁聊天介面（Chat UI）**：在瀏覽器以聊天室方式進行，可同時管理多份需求整理。

## 專案結構

```text
.
├── main.py                 # 載入環境、產生 graph 圖表、啟動 runner
├── ui_server.py            # Chat UI 本機 server（session 管理與主控台 runner 的串接）
├── ui/
│   ├── index.html          # Chat UI 頁面結構
│   ├── style.css           # Chat UI 樣式
│   └── app.js              # Chat UI 對話與 session 邏輯（Vanilla JS）
├── prompt.py               # 各個 LLM node 使用的 prompt
├── agent/
│   ├── graph.py            # StateGraph、node 與 edge 的組裝
│   ├── node.py             # 各階段的 node 實作
│   ├── state.py            # AgentState 與初始 state
│   ├── tools.py            # 定義 Tools
│   ├── models.py           # LLM 設定
│   └── runner.py           # stream、HITL resume 與 CLI 主迴圈
├── excalidraw/
│   └── scene.py            # 由 graph 結構產生 Excalidraw 場景（純建構）
└── models/
    └── ReviewAction.py     # interrupt 階段使用者回覆的結構化資料
```

### Graph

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

兩種圖表生成方式並存且互不影響：Mermaid PNG 使用 LangGraph 底層的 Mermaid renderer，如果環境無法連線到 renderer，仍會保留 `.mmd` 原始碼；Excalidraw 原始檔由 `excalidraw/scene.py` 純 Python 產生（恆常寫出），PNG 則需 Node.js／`npx` 呼叫 `mcp-excalidraw-server` 離線轉檔（首次執行會下載），無法使用時仍會保留 `.excalidraw`，可手動以 `npx -y mcp-excalidraw-server render artifacts/graph.excalidraw --out artifacts/graph-excalidraw.png` 轉檔。虛線為條件邊、實線為直接邊。

Agent 透過 graph 控制流程，而不是單純透過單一個大型 prompt 或無限迴圈完成，每個 node 負責一個工作階段，彼此以 edge 連結。目前的主要流程是：

1. `func_require` 蒐集使用者的功能性需求。
2. `scoreFr` 呼叫 LLM，評估需求完整度、整理需求，並產生追問建議。
3. `func_require` 與 `scoreFr` 之間形成循環，直到需求達到條件。
4. `wrapup` 產生完整需求草稿與簡短 outline。
5. `review` 暫停流程（interrupt），等待使用者檢視草稿。
6. `classify_review` 將使用者回覆解析成下一步 action。
7. 根據 action 前往儲存、改善、重置、回答問題或重新回到 review。

### HITL、Interrupt 與 Resume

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

使用者回答後，主迴圈使用 `Command(resume)` 繼續執行，進入 `classify_review` 後，再決定後續要儲存、改善、重置或回答問題：

```python
Command(resume={"response": response})
```

網頁 Chat UI 的 review 階段沿用相同的暫停／續行機制，差別只在於回覆來自瀏覽器輸入框（見下方「網頁聊天介面」的操作方式）。

### 可調整的項目

- 將 `InMemorySaver` 換成 SQLite 或 PostgreSQL checkpointer，實作真正意義上的狀態儲存。
- 為各個 node 與 routing function 補上單元測試。
- 將 node 中的 `input()` 抽離，讓 HITL 改由 API、Web UI 或事件佇列提供輸入（Chat UI 目前以執行期 adapter 在不改原碼的前提下銜接同一佇列；長期仍可將 `func_require` 改為 interrupt 模式，徹底移除 node 內的 `input()`）。
- HITL 新增 Edit 選項直接提供使用者修改 state。
- 將 LLM chain 的 `invoke()` 與 streaming 介面進一步拆開，區分完整結果與即時 token 事件。
- 增加錯誤處理與 retry policy，觀察失敗時 checkpoint 如何協助恢復。

## 快速開始

需求環境：Python `>=3.13`，建議使用 [uv](https://docs.astral.sh/uv/) 管理虛擬環境與依賴。

建立 `.env`，設定 Gemini API key：

```env
GOOGLE_API_KEY=your_api_key
```

```bash
# 套件同步
uv sync
# 主控台啟動
uv run python main.py
```

如果使用既有 virtual environment，也可以執行：

```bash
./.venv/bin/python main.py
```

## 使用流程

1. **描述需求**：依提示逐則輸入你想要的功能性需求（預設至少 5 則）。你可以直接敘述，也可以回答 LLM 針對不清楚之處提出的追問。
2. **完整度評估**：需求敘述送出後，LLM 會評估完整度並整理內容；若發現資訊不足，會提出建議問題請你補充，直到完整度達標或追問回合用盡。
3. **產生草稿**：系統會產生完整的需求草稿與一份簡短大綱（outline），並暫停等待你檢視。
4. **檢視與回覆**：閱讀草稿後，以自然語言告訴系統下一步要做什麼，例如：
   - 「存檔」、`s`、`save`：接受草稿並存成 Markdown 檔案（預設 `requirements.md`，回覆時也可以指定檔名）。
   - 描述想修改、補充或刪除之處：回到需求蒐集階段繼續完善草稿。
   - 「重新開始」：清除目前進度，重新敘述需求。
   - 對草稿內容提問：系統會依草稿回答，不會修改草稿，回答後再回到檢視階段。
   - 若系統無法判斷你的意圖，會說明原因並回到檢視階段請你重新回覆。
5. **存檔完成**：確認存檔後，需求草稿會寫入指定的 Markdown 檔案，流程結束。

在主控台的檢視（review）階段輸入 `/status` 或 `/history`，可以查看目前對話的狀態與歷程紀錄；這兩個指令不會被送進需求整理流程。

## 網頁聊天介面（Chat UI）

![rqAgent Chat UI：左側為多個 session 清單，右側為進行中 session 的對話](artifacts/ui-chat.png)

截圖畫面：左側同時進行三份需求整理（健身房會員管理、線上捐款、出勤打卡），右側是進行中 session 的對話，標題列顯示敘述進度與目前狀態。

### 啟動方式

先完成上方「快速開始」的 `.env` 設定與 `uv sync`，再執行：

```bash
uv run python ui_server.py
```

啟動後在瀏覽器開啟 <http://127.0.0.1:8000>。如果 8000 已被占用，可用 `--port` 換一個埠號，例如 `uv run python ui_server.py --port 8080`。

## 操作方式

- **新增與管理多個 session**：點左欄「+ 新增 session」即可開始一份新的需求整理（建立後 rqAgent 會先打招呼並提出第一個問題，再由你回答）；每個 session 獨立進行、互不干擾，可隨時切換、改名（✎ 改名，新 session 的標題會自動取第一則訊息的前 24 字）或刪除（🗑 刪除）。左欄每條 session 會顯示目前狀態（啟動中、處理中、等待你的回覆、等待 Review、已完成、錯誤）、訊息則數與最後更新時間。重新整理瀏覽器頁面不會遺失正在進行的對話。
- **對話內容**：需求蒐集的提問（預設至少 5 則、LLM 追問問題）會以對話泡泡呈現；完整度分數、Token 使用量與存檔結果會以系統訊息顯示；標題列即時顯示「需求敘述 n/m 則」與完整度分數。以 Enter 送出訊息（中文組字中的 Enter 只確定候選字，不會送出；如需換行，請分則送出）。LLM 處理中送出的訊息會先排入佇列，於下一個提問時才送出。
- **檢視草稿（Review）**：草稿大綱會直接顯示，完整草稿可展開閱讀。輸入框上方會出現快捷回覆：「存檔（save）」可直接送出、「改善草稿」與「詢問問題」會把開頭寫入輸入框待你補完，或直接輸入任何自然語言回覆（例如 `s`、想修改的地方、想問的問題），效果與主控台相同。在此階段輸入 `/status` 或 `/history` 可以查看狀態與歷程紀錄。

## 注意事項

- 網頁介面僅供本機使用，預設只綁定 `127.0.0.1` 且沒有登入驗證，請不要對外公開存取。
- 所有進行中的 session 只存放在 server 執行期間：關閉或重啟 `ui_server.py` 後，未完成的對話會遺失，請重新建立 session。
- 已完成或出錯的 session 無法再送出訊息，點「+ 新增 session」即可開始下一份需求整理。
- 同時進行多個 session 會同時呼叫 LLM，請留意 API 用量與費用。
- 主控台與網頁介面同時使用時，兩邊存檔會寫入同一個檔案，後存檔者會覆蓋先存檔的結果，建議兩種方式擇一使用。
- 執行 server 的主控台視窗會顯示處理流程訊息，多個 session 並行時訊息會交錯出現，屬正常現象；畫面上的進度和結果不受影響。
