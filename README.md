# AU_REE_V4

從澳洲稀土礦業原報與 GIS 圖層取得證據，建立 SQLite 知識圖譜，再由 Python 篩選可比較的資料，產出可追溯的多準則決策分析（MCDA）。

**Phase 0 進度**　P0.1 合成評測已通過。P0.2 的庫外快照已執行自動預檢。獨立盲測家族、原件證據與必要題型仍不足，尚無 V4 文件理解成績。

- [開發計畫與各階段驗收標準](DEVELOPMENT_PLAN.md)
- [Codex 工作指引](AGENTS.md)

## 離線重跑 P0.1

在 repo 根目錄使用 Python 3.11 以上版本。合成評分器只需標準函式庫。Linux 上的搜尋隔離測試另需系統的 libseccomp.so.2 與 /proc。

```bash
python -m unittest discover -s tests -v
python -m benchmarks.evaluate --gold benchmarks/fixtures/gold.jsonl --predictions benchmarks/fixtures/predictions.jsonl
```

五題皆為虛構。A 首答正確，B 首答同頁同值但錯列、第二位正確，C 正例拒答，D 反例拒答，E 未標註。完整 Top 1 應為 1/3、Top 5 為 2/3、已答精確率 1/2、正確拒答率 1/1、答題率 2/4，未標註 1 題。這些數字只用來檢查計分。

### 評分資料契約

兩個 UTF-8 JSONL 檔每題各一行，以唯一的 `id` 配對。重複、未知、缺漏或格式錯誤會非零退出。先凍結預測及其指紋，再交獨立評分程序讀取答案。真實檔案與逐題診斷都應留在庫外。

- [答案格式](benchmarks/fixtures/gold.jsonl) 含 `family`、`split`（dev、validation、blind）、`status`（positive、negative、unlabelled）。只有正例的 `accepted` 含一組以上的完整替代答案。
- [預測格式](benchmarks/fixtures/predictions.jsonl) 使用 `action`。answer 取有序 `candidates` 第一筆為實際回答。缺證據時仍保留原始字串，例如 `{"value":"99"}`，計為誤答。abstain 與 error 都送空陣列，error 另附非空的 `error` 原因。系統錯誤不算成功拒答。
- 每筆證據須與一筆完整標註相符。原文值使用字串，保留精度。文件 ID 代表特定版本，實體頁從 1 起算，`bbox` 使用同一 PDF 座標系的 [左, 上, 右, 下]。段落以 `paragraph` 取代表名、列與欄。P0 以固定標註框精確比對，未另訂座標容差。依版本、頁、框去重保留首次候選。未標註題不參與比率。
- 需前頁標籤或多層表頭的案例，在證據中另附非空的 `context` 陣列。每項為同文件的 `{"page":2,"bbox":[10,20,30,40],"text":"Whole ore"}`，依父至子排列，座標不得重複。參考標註限數值所在頁或緊鄰前頁。評分逐項精確比對。舊單格案例仍使用原格式。表格僅由程式和 OCR 解析，禁止交給 LLM 讀表或審定。
- 結果含各切分、逐題原因與正確候選位置。每項比率列分子 n、分母 d，零分母 rate 為 null（待驗）。正式驗收只看凍結的獨立切分。成功退出表示輸入可評分。

## P0.2 庫外清冊預檢

```bash
python -m benchmarks.inventory --manifest /private/study/manifest.jsonl --gold /private/study/gold.jsonl
```

以上路徑為佔位。清冊每行一個 JSON 物件，id 在全檔唯一。每個 document、gis 都要有 `path`（清冊目錄內相對路徑）及原件位元組的 `sha256`。同一原件只登記一次。

| kind | 其他欄位 |
|---|---|
| document | id 對應答案的 document。必填 project、family、split、links。links 為發行人、別名、共同專案及關聯版本的非空識別鍵陣列，如 `["issuer:X","version:V"]`。共用鍵必須歸入同一家族 |
| gis | 以一份自含檔或封裝檔代表一個測試圖層。另備獨立對照、版本、CRS、角色與誤差設定 |
| relation | documents 為同家族的至少兩個不同文件 ID。每行對應一組待獨立核對的關係案例 |

文件可加 tags 陣列，使用 native、scan、continued、tiered、multiple_deposits、multiple_estimates、multiple_bases。檢查輸出包含指紋、切分、題型及數量缺口。共享專案、識別鍵或家族跨組會報錯。未提供的別名無法自動推知。零數量缺口也不代表已完成授權、原文、反例、GIS 或關係的自動核驗。

另可附加 `--history /private/study/history.jsonl`。每行含唯一 id、歷史清冊來源的 sha256 及由庫外程序產生的非空 links，如 `["family:F","project:P","issuer:X","sha256:…"]`。以完全相同的識別鍵比對，按家族去重。缺歷史清冊回傳 missing，命中回傳 overlap，no_key_match 只代表所提供鍵未命中。blind_without_match 不能單獨證明盲測獨立。重複的文件組合即使順序相反也只允許登記一次。

所有階段自動檢查。原件不足、衝突或驗證不完整時隔離並記錄理由。不得要求人工核對或文件確認。

### 原件解析、索引與搜尋隔離

`benchmarks.isolation.seal_worker()` 僅用於獨立、單執行緒的 Linux 評測子程序，限制不可撤銷。父程序用全新直譯器啟動子程序，只保留標準輸入、輸出和錯誤三條管線，清除不需要的環境變數並關閉繼承的檔案。先匯入受信任的程式與函式庫，再由 `serve_documents(process)` 安裝限制。父程序收到 `SEALED` 後才傳送核准的問題、必要中繼資料及原件位元組。子程序核對 SHA-256，於記憶體內解析、建索引及排序。禁止預載答案。子程序無法開啟新檔、建立網路連線或啟動其他程序。限制失敗時停止該次評測，禁止改用未隔離的程序。

每筆請求包含 JSON 標頭（含 `sha256`，上限 1 MiB）與原件（上限 128 MiB），各以前置 8 位元組無號小端序長度分框。回應每行一筆 JSON。框架截斷、長度異常或雜湊不符即中止。

父程序負責驗證輸入清冊與傳輸，答案建置及評分另行執行，均在子程序限制範圍外。必須另驗證輸入清單、標註不可見、輸出指紋與未見家族，才可認列正式盲測。非 Linux 平台跳過隔離測試時按待驗處理。

## 交給 Codex 接續

> 先讀 AGENTS.md 及 DEVELOPMENT_PLAN.md，重跑 P0.1。限 Phase 0，核對 P0.2 庫外資料授權、來源清冊、分層、家族隔離與獨立自動標註。按計畫列出缺件及實際驗收證據。真實資料不足時保留待驗，勿擴充後續模組。最後列出下輪開發事項和驗收條件。
