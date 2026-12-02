# AI-ORID 系統研究資料蒐集與分析可行性稽核

| 項目 | 內容 |
|------|------|
| 稽核日期 | 2026-11-25 |
| 稽核範圍 | 唯讀：前端／後端／Schema／API／研究摘要機制 |
| Git branch | `main` |
| Commit hash | `aab905d23ec5bb3efb5b4c861e7d12fdc6259492`（`11/24 week_one`） |
| 第一本繪本對應週次 | Week 1（O・R）→ Week 2（I・D）→ Week 3（整合寫作）；`book_unit=1` |
| 狀態標記 | **已實作**／**尚未實作**／**無法確認** |

> **重要聲明**：本報告僅描述系統「可記錄／可匯出」的機制。實驗進行中，**不代表每位學生屆時皆有完整資料**。本報告不含任何學生個人資料，亦不預測實驗結果。

---

## 一、第一本繪本（Week 1–3）課程對應

| 週次 | kind | 可寫階段 | 程式依據 |
|------|------|----------|----------|
| 1 | `orid` | O, R | `fastapi_backend/app/content/week_plan.py` L37–41；`nextjs-frontend/lib/orid/week-flow.ts` L56–58 |
| 2 | `orid` | I, D（可讀 Week 1） | 同上 |
| 3 | `synthesis` | 整合稿 `synthesis_draft`（可讀 Week 1–2） | 同上 |

同一 `book_unit=1` 共用一個 `OridSession`（聊天／回饋歷程跨週延續）；寫作與研究摘要仍以 **academic week** 分列。

---

## 二、總表：資料項目 × 組別 × 儲存 × 邏輯 × 分析 × 限制

| 資料項目 | 實驗組 | 對照組 | 儲存欄位 | 紀錄邏輯 | 可進行的分析 | 限制 |
|---|---|---|---|---|---|---|
| 研究分組條件 | ✅ 已實作 | ✅ 已實作 | `user.orid_condition`（`experimental`／`control`）；`orid_sessions.condition`（執行時多為 `genai`／`control`） | 帳號建立／指派時寫入；session 建立時帶入；研究摘要列建立時 **snapshot** `condition`（之後改組不回溯） | 分組比較、條件共變項 | 摘要表 `condition` 不會因事後改組而更新（設計如此） |
| ORID 各階段寫作內容（O/R/I/D 的 d1／d2） | ✅ | ✅ | `orid_week_submissions.content`（JSON `orid_writing_v1` → `stages.{O,R,I,D}.{d1,d2}`） | `POST /writings` upsert：同 `(user_id, session_id, week)` **覆蓋** `content`；autosave／draft／submit／控制組檢查皆可能寫入 | 最終稿文本分析、字數／結構編碼、人評 RQ1 | **無版本歷史**；僅保留最後一次寫入。Week 1 稿在 Week 1 列、Week 2 在 Week 2 列。`word_count` **只計 d1**（見下） |
| ORID 整合寫作內容 | ✅ | ✅ | 同上 `content` → `synthesis_draft`（Week 3） | 同上 upsert 覆蓋 | 整合稿人評、長度、修訂後最終稿 | 無歷程稿；中間版本遺失 |
| 寫作內嵌 AI／檢查回饋（形成性） | ✅ 完整文字 | △ 僅 pass／fail 與 checklist 狀態 | JSON 內 `stages[S].feedback[d1\|d2]`（`ok, praise, missing, suggestions, example, …`）；整合：`synthesis_feedback`、`synthesis_rubric_levels` | 實驗組：教練／feedback API 寫入；對照組：`/control-check` 寫入 `ok`／levels，**不給個人化提示全文** | 實驗組過程性回饋內容質性分析；對照組達標與否歷程（若仍留在最終 JSON） | JSON 內 feedback **會被後次回饋覆蓋**；非正式效標（見 brief §8） |
| 初稿與修訂稿（完整文本歷史） | ❌ 尚未實作 | ❌ 尚未實作 | — | 僅最終 `content` + 指紋式 `revision_count` | 無法還原「第 N 次草稿全文」 | 只能用計數近似「有無修改」，不能做逐稿 diff |
| 寫作字數 `word_count` | ✅ | ✅ | `orid_weekly_research_summaries.word_count` | autosave 與 draft／submit 皆刷新；ORID 週＝該週可寫階段 **d1** 去空白字元數加總；整合週＝`synthesis_draft` | RQ3 投入指標；組間比較 | **不含 d2、不含聊天字數**；是字元數非詞彙數；僅反映「當下最新稿」 |
| 儲存次數 `save_count` | ✅ | ✅ | `orid_weekly_research_summaries.save_count` | 僅 **draft／submit** +1；**autosave 不計** | 主動儲存行為比較 | 若學生高度依賴 autosave、少按儲存，會偏低；勿解讀為「總寫作次數」 |
| 修訂次數 `revision_count` | ✅ | ✅ | `orid_weekly_research_summaries.revision_count` | 內容指紋（SHA1）相對上次變更則 +1；首次非空只建 baseline 不計；autosave 有 **15 秒 debounce**；draft／submit 無 debounce | RQ3 修正行為近似指標；組間比較 | debounce 與程序重啟會低估；空白↔有字的第一次不計；非語意修訂次數 |
| 繳交標記 `is_submitted` | ✅ | ✅ | `orid_weekly_research_summaries.is_submitted` | 僅 `save_intent == "submit"` 設為 True | 完成率、篩選分析樣本 | **research-export CSV 未匯出此欄**（僅 overview JSON 有）；未按繳交≠無寫作資料 |
| 引導使用次數 `guide_use_count` | ✅（按回饋） | ✅（按固定提示） | `orid_weekly_research_summaries.guide_use_count` | 實驗：每次 feedback／synthesis feedback +1；對照：`POST /prompt-usage` 依 `prompt_view_count` 累加。**控制組檢查鈕不算引導** | RQ3 引導資源使用；組間比較（定義不同，需在方法章說明操作型定義） | 兩組「引導」操作不同質；教師 summary 常把此欄別名成 `prompt_view_count` |
| AI 回饋請求與結果（結構化事件） | ✅ | ❌ 正常路徑不寫 | `orid_stage_attempts`（draft 快照、`student_text`,`word_count`,`source`…）；`orid_feedback_events`（`ok,praise,missing_json,suggestions_json,example`） | `_try_dual_write_feedback`：**append**；實驗組 `writing-coach/chat`（`feedback_button`）與 `/writings/feedback` | 實驗組回饋次數、通過率、文本快照序列（近似修訂鏈） | 對照組 API 403，無對等事件列；不可直接組間比較「回饋事件數」 |
| 固定提示使用紀錄 | △ 非主路徑 | ✅ | 摘要：`guide_use_count`；徽章列可有 `prompt_view_count`（常為 0） | `/prompt-usage` → `bump_guide_use` | 對照組提示使用強度 | 徽章表 `prompt_view_count` **≠** 研究用 `guide_use_count`；勿混用 monitoring CSV 的 `badge_prompt_view_count` |
| AI 對話紀錄 | ✅ | ❌ 實務上幾乎無 | `orid_chat_messages`（`session_id,stage,sender,text,created_at`）**append** | 實驗組歡迎訊息＋每次教練往返；對照組跳過 welcome，且 chat／feedback 403 | 實驗組對話輪數、質性歷程；需用週次時間窗切分（同 session 跨 Week 1–3） | 對照組無對等資料；不可組間比較對話量 |
| 控制組檢查（靜默 pass／fail） | ❌（403） | ✅ | 寫入週提交 JSON 的 `ok`／`synthesis_rubric_levels`；**不** dual-write attempt／event；**不** bump `guide_use_count` | `POST /control-check`；後端可呼叫與實驗組相同之評分邏輯，但學生端僅 checklist／短句 | 對照組達標嘗試（若最終 JSON 仍保留）；過程次數**未**獨立 append 表 | 檢查次數無專用事件表；中間 ok 狀態可能被後續寫作覆蓋 |
| 徽章紀錄 | ✅（品質／階段徽章） | ✅（鼓勵向徽章） | `orid_badge_events`（`badge_id,task_type,condition,word_count,feedback_count,…`）**首次獲得 append**；摘要 `badge_count` | 達標／鼓勵路徑寫入；同 `(user,session,week,badge_id)` 唯一，重複跳過 | 參與／歷程描述；組間「徽章組」不同質 | **非正式學習成效 DV**（brief §8）；兩組 badge set 不同，不宜直接比徽章數當成效 |
| 安全審核事件 | ✅（若觸發） | ✅（若觸發） | `orid_safety_events`（指紋、level、category；**不存原文**）append | 安全管線觸發時 | 事件率、類別分布（去識別） | 無原文；與寫作品質無直接對應 |
| 系統自動評分（正式效標） | ❌ 尚未實作（刻意） | ❌ | 摘要表 `orid_score`／`sel_score`／`total_score` 為 **legacy 相容欄位**，現行不寫正式 DV | AI `ok`／rubric_level_estimate 僅形成性 | 不可當 RQ1／RQ2 正式分數 | brief §8、§9 明確禁止 |
| 教師後測／人評分數 | ✅ 機制已實作 | ✅ | `orid_post_test_scores`（`student_id,week,stage,score,max_score,rubric_id,note`）upsert | 教師 API 登錄；同 `(student,week,stage)` **覆蓋** | RQ1／RQ2 正式人評（若教師完成登錄） | **分數不會自動產生**；需人工評分後才有資料 |
| 紙本 ORID 前測分數 | ❌ 尚未實作（系統內） | ❌ | — | 僅 UI 閘門 `ORID_PRETEST_OPEN`／`ORID_PRETEST_FINISHED`（`orid-week-access.ts`） | 需紙本／外表單另存後以帳號對齊 | **無法單靠 DB 匯出前測分數** |
| SEL 前測／科技接受度問卷 | ❌ 尚未實作（系統內） | ❌ | — | RQ4／SEL 前測依 brief：課堂另測後與帳號對齊 | 配對分析可行前提＝外部檔有學號／帳號鍵 | 系統不存問卷原始答題 |

圖例：✅ 雙組皆有對等或可用紀錄；△ 部分／定義不同；❌ 無或不可用。

---

## 三、各資料項目說明（觸發、覆蓋、匯出）

### 3.1 寫作內容（ORID + 整合）

- **表／欄**：`orid_week_submissions.content`（Text JSON）。
- **觸發**：`POST` 寫作儲存（`orid.py` L4335–4377）：`on_conflict_do_update` 覆蓋同週列。
- **歷史**：覆蓋；**無** draft 版本表。瀏覽器 local draft **非**研究庫。
- **組別**：兩組同一路徑。
- **匯出**：教師 monitoring `/export` 可帶出各段文字；research-export **不**含全文（僅計數）。全文需 DB／專用查詢或 monitoring CSV。
- **限制**：最終稿偏差；d2 若有使用需從 JSON 另算。

### 3.2 研究摘要計數（RQ3 核心）

- **表**：`orid_weekly_research_summaries`（`models.py` L310–355）。
- **服務**：`fastapi_backend/app/services/orid_research_summary.py`。
- **觸發摘要**：

| 欄位 | 觸發 | 覆蓋／累加 |
|------|------|------------|
| `word_count` | autosave／draft／submit | 覆寫為當下計算值 |
| `save_count` | draft／submit | 累加 |
| `revision_count` | 指紋變更 | 累加（autosave debounce 15s） |
| `guide_use_count` | 實驗回饋／對照 prompt-usage | 累加 |
| `badge_count` | 徽章同步 | 取已獲徽章集合大小 |
| `is_submitted` | submit | 設 True（不因再 autosave 清回） |

- **匯出**：`GET .../classes/{class_id}/research-export`（`teacher.py` L1336–1408）→ CSV：`word_count,save_count,revision_count,guide_use_count,badge_count,earned_badges`（**缺 `is_submitted`**）。Overview JSON 含 `is_submitted`。

### 3.3 AI 回饋雙寫（實驗組）

- **表**：`orid_stage_attempts` + `orid_feedback_events`（append）。
- **觸發**：`_try_dual_write_feedback`（`orid.py` ≈L2597+）；教練 feedback_button、`/writings/feedback`。
- **對照組**：chat／writings/feedback **403**（≈L3321–3322、L4120+）；無對等列。
- **分析價值**：實驗組內回饋序列與當下 `student_text` 快照（近似修訂鏈）；**非**組間對稱指標。

### 3.4 固定提示（對照組）

- **觸發**：`POST /prompt-usage`（`orid.py` L2933–2957）→ `bump_guide_use`。
- **控制檢查**：`/control-check`（L3208–3288）不算 `guide_use_count`（註解於 `bump_guide_use` L324–326）。

### 3.5 對話

- **表**：`orid_chat_messages` append。
- **實驗組**：歡迎＋師生／AI 往返。
- **對照組**：welcome 跳過；主路徑無教練對話。
- **限制**：Book1 共用 session；跨週分析需時間窗或 stage／week 推論。

### 3.6 徽章

- **表**：`orid_badge_events`；唯一鍵避免重複寫入。
- **兩組 badge 定義不同**（`week_plan.py` badge 區段）；研究 CSV 僅排序輸出 participation 向 id。

### 3.7 人評後測

- **表**：`orid_post_test_scores`；教師登錄後才有。
- **與紙本前測**：系統**無**前測分數表；配對需外部資料 + `user.id`／登入帳／班級座號。

---

## 四、未來可進行的研究分析（依現有實作）

### 4.1 可直接量化（系統欄位）

| 指標 | 組間比較 | 備註 |
|------|----------|------|
| `word_count`（週／書） | ✅ 適合 | 操作型定義需寫明（d1／字元） |
| `save_count` | ✅ | 受 UI 儲存習慣影響 |
| `revision_count` | ✅ | 近似值；方法章說明 debounce |
| `guide_use_count` | ✅（謹慎） | 兩組引導介質不同，屬「引導資源使用」而非同一行為 |
| `is_submitted`／完成率 | ✅ | 建議用 overview／DB，因 CSV 缺欄 |
| `badge_count`／徽章種類 | △ 描述性 | 不宜當主要成效 |
| 實驗組 feedback 次數／ok 率 | ❌ 僅單組 | 對照無事件表 |
| 實驗組對話輪數 | ❌ 僅單組 | |

### 4.2 適合實驗組 vs 對照組

- RQ3 投入／修正：`word_count`、`save_count`、`revision_count`、（定義清楚後的）`guide_use_count`、繳交率。
- RQ1／RQ2：**同一套人評**後之整合稿／ORID 稿分數（`OridPostTestScore` 或紙本／外表評分後匯入分析檔）。
- 最終寫作文本長度／結構（從 `content` 另算，可含 d2）。

### 4.3 僅適合單組（多為實驗組）

- AI 回饋內容、missing／suggestions、attempt 文本序列。
- 教練對話質性／輪數。
- 形成性 `ok`／rubric_level_estimate 歷程。

### 4.4 需額外人工評分或編碼

- RQ1 反思寫作品質、RQ2 SEL 表現（brief §9）。
- 寫作歷程質性主題編碼（系統無主題碼）。
- 若需「初稿→修訂稿」語意進步：現況**無法**自動取得完整歷史，需改蒐集策略或課堂另存（本稽核僅建議、未改碼）。

### 4.5 與紙本 ORID 前測、SEL 前測配對

| 資料 | 系統內 | 配對方式 |
|------|--------|----------|
| 帳號／班級／條件 | ✅ `user`、`student_class_memberships`、`orid_condition` | 鍵：學生 UUID、email／login、seat_no |
| 紙本 ORID 前測分數 | ❌ | 外部檔 + 上述鍵 |
| SEL 前測 | ❌ | 同上 |
| RQ4 科技接受度 | ❌（brief：不在系統內） | 同上 |

**結論**：配對**可行**，但依賴研究者維護外部分數檔與帳號對照；系統本身不保證前測完整性。

### 4.6 僅用第一本繪本（Week 1–3）可做的研究

在學生完成三週並有對應摘要／寫作列的前提下，**已實作機制可支持**：

1. **準實驗組間比較（RQ3）**：三週（或書級加總／平均）之字數、儲存、修訂、引導使用、繳交。
2. **寫作產出描述**：Week 1 O/R、Week 2 I/D、Week 3 整合稿最終文本（人評 RQ1／RQ2）。
3. **實驗組歷程研究**：回饋事件與對話（單組）。
4. **與前測配對的共變／增益分析**：若外部前測齊全。
5. **不足以單獨宣稱**：系統自動評分成效、完整草稿演化曲線、對照組 AI 對話等價比較。

---

## 五、研究資料完整性風險與建議（不修改系統，僅建議）

### 5.1 覆蓋／遺失風險（已確認）

| 風險 | 依據 | 建議（營運／分析層） |
|------|------|----------------------|
| 寫作 JSON 覆蓋 | `uq_orid_week_submissions_user_session_week` + upsert | 研究凍結日對 Week 1–3 做 DB dump／匯出定稿；勿假設可還原課堂中途稿 |
| JSON 內 feedback 覆蓋 | 同 key 覆寫 | 實驗組過程回饋以 `orid_feedback_events` 為準 |
| 修訂計數低估 | 15s debounce；in-process 狀態 | 報告為「系統紀錄之修訂次數」；敏感分析可輔以 attempt 次數（僅實驗組） |
| `save_count` 低估 | autosave 不计 | 方法章區分「明確儲存」與「內容變更」 |
| `guide_use` 不同質 | 回饋 vs 提示卡 | 操作型定義分開寫；避免宣稱「同一行為」 |
| 徽章／摘要 best-effort | research summary 失敗不擋主流程 | 分析前檢查摘要列缺失率 |
| 未繳交 | `is_submitted=0` 仍可能有 autosave 稿 | 定義分析樣本時同時看 `word_count`／`content`，勿只看繳交 |

### 5.2 重要但目前未記錄（已確認尚未實作）

1. 寫作全文版本歷史（初稿／每次修訂全文）。
2. 紙本 ORID／SEL 前測分數表。
3. RQ4 問卷答題。
4. 對照組檢查次數的 append-only 事件表。
5. 正式 AI 效標分數（刻意不作為 DV）。
6. research-export 未含 `is_submitted`、未含寫作全文。

### 5.3 易造成統計誤解的計數

| 計數 | 易誤解為 | 實際 |
|------|----------|------|
| `word_count` | 詞數／全文字數 | 去空白**字元**；ORID 週僅 **d1** |
| `save_count` | 寫作次數 | 明確 draft／submit 次數 |
| `revision_count` | 語意大幅度修改次數 | 指紋變更次數（含 debounce） |
| `guide_use_count` | 兩組同義「求助」 | 實驗＝AI 回饋次數；對照＝提示使用量 |
| `badge_count` | 學習成效 | 歷程／參與；組間徽章規則不同 |
| monitoring `badge_prompt_view_count` | 固定提示使用 | 來自徽章事件欄，常與 `guide_use_count` 不一致 |

### 5.4 是否足以支援後續研究（稽核結論）

| 研究取向 | 以第一本繪本系統資料 | 條件 |
|----------|----------------------|------|
| RQ3 投入與修正（量化組間） | **大致足夠（已實作）** | 樣本有摘要列；方法章寫清操作型定義與限制 |
| RQ1／RQ2 成效 | **系統僅提供文本載體＋人評欄位** | 必須完成人評；AI ok 不可當正式 DV |
| RQ4 | **系統不足** | 需外部問卷 |
| 前測共變 | **系統不足** | 需外部前測檔配對 |
| 草稿演化／過程寫作研究 | **不足**（無版本史） | 實驗組可以 feedback attempts 作有限替代 |

**總評**：現行程式對 **GCCCE 取向的 RQ3 量化＋人評文本** 具備可稽核的資料管線；對 **前測／問卷／完整修訂稿歷史** 需依賴系統外程序。實驗進行中應定期（建議每週下課後）以觀察帳匯出 research CSV，並另備 DB 備份以避免僅依賴可覆蓋之 `content`。

---

## 六、匯出與取得途徑（不含 PII 示例）

| 途徑 | 路徑／端點 | 內容 | 權限 |
|------|------------|------|------|
| 研究 CSV | `GET /teacher/classes/{class_id}/research-export` | 週計數＋徽章 id | 研究觀察帳 |
| 研究 overview JSON | teacher research overview | 含 `is_submitted`、組平均等 | 同上 |
| 監控 CSV | `GET .../export` | 文本、回饋點擊、後測欄等 | 教師／觀察 |
| 學生 summary | `GET .../students/{id}/summary` | 各段文字、guide 別名等 | 教師 |
| 直接 DB | 上列表格 | 最完整 | 營運備份；分析時去識別 |

---

## 七、程式碼依據索引（路徑與行號）

| 主題 | 檔案 | 行號（約） |
|------|------|------------|
| Book1 週計畫 | `fastapi_backend/app/content/week_plan.py` | L1–46, L77–108 |
| 前端週流 | `nextjs-frontend/lib/orid/week-flow.ts` | L56–58 |
| User 條件 | `fastapi_backend/app/models.py` | L15–21 |
| Session／Chat／Safety | 同上 | L47–114 |
| WeekSubmission | 同上 | L117–134 |
| StageAttempt／FeedbackEvent | 同上 | L212–257 |
| PostTestScore | 同上 | L260–281 |
| BadgeEvent | 同上 | L284–307 |
| WeeklyResearchSummary | 同上 | L310–355 |
| 字數／修訂／儲存／引導／繳交 | `fastapi_backend/app/services/orid_research_summary.py` | L35–37, L69–96, L134–161, L226–337 |
| 寫作 upsert＋摘要 hook | `fastapi_backend/app/routes/orid.py` | L4335–4377 |
| prompt-usage | 同上 | L2933–2957 |
| control-check | 同上 | L3208–3288 |
| 實驗組 dual-write／403 | 同上 | L2597+, L3321–3322, L3545+, L4249+ |
| research-export CSV | `fastapi_backend/app/routes/teacher.py` | L1336–1408 |
| guide→prompt_view 別名 | 同上 | L683–695, L778 |
| 前測閘門（無分數表） | `nextjs-frontend/lib/orid-week-access.ts` | L15–37 |
| RQ 對應說明 | `docs/thesis_system_design_brief.md` | §8–§9（約 L282–303） |

---

## 八、狀態總覽（已實作／尚未實作／無法確認）

### 已實作

- Week 1–3 寫作 JSON 持久化（覆蓋式）。
- 研究摘要：字數、儲存、修訂、引導、徽章數、繳交旗標。
- 實驗組：聊天、attempt／feedback 雙寫、形成性回饋 JSON。
- 對照組：固定提示使用計數、靜默檢查、鼓勵徽章。
- 教師／觀察帳研究匯出與監控匯出。
- 人評後測分數表結構與 API。

### 尚未實作

- 寫作版本歷史／初稿永久保存。
- 紙本 ORID／SEL 前測分數入庫。
- 系統內 RQ4 問卷。
- 對照組檢查事件 append 表。
- 將 AI 分數作為正式 RQ1／RQ2 DV（且設計上不應作為）。
- research-export 輸出 `is_submitted` 與全文。

### 無法確認（需現場／DB 實查，本稽核未查正式庫）

- 每位學生 Week 1–3 是否皆已產生摘要列與非空 `content`（取決於課堂完成度與網路）。
- 教師是否已開始登錄 `orid_post_test_scores`。
- 外部前測／SEL／RQ4 檔是否已建立可對齊鍵。
- 正式環境是否曾有摘要 best-effort 失敗導致個別計數缺口（需對帳）。

---

*本檔為 2026-11-25 針對 commit `aab905d23ec5bb3efb5b4c861e7d12fdc6259492` 之唯讀稽核產出；之後若計數定義或匯出欄位變更，請以新 commit 重跑對照。*
