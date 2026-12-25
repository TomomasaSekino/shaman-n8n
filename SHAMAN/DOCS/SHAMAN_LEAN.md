# SHAMAN の本番 Workflow（40 ノード以内）

- 作成日：2026-12-02（オーナー指示：本番を 40 ノード以内にする。既存は書き換えず、別名のコピーとして作る）
- 生成：`python generate_workflows_lean.py` → `workflows/SHAMAN_Lean.json`（40 ノード、S03）
- 状態：**本番**（PR-B、2026-12-04）。名前 `SHAMAN`・Webhook `blog-pipeline-upload`・予定の実行（毎日 06:00）は前の本番と同じ。配備は、前の本番と同じ n8n の Workflow を上書きする（実行の履歴を引き継ぐ）。
- 前の本番（`generate_workflows.py` → `SHAMAN_Workflow.json`、127 ノード）は、切り戻し（§8）と工程のコードの元として、生成とテストを残す。配備はしない。
- 以下の「本番」は、前の本番（`SHAMAN_Workflow.json`）のこと。

## 1. 作り
本番の `generate_workflows.buildWorkflow()` が生成したノードのコードを、そのまま関数として取り込み、ノードの組み方だけを変える。プロンプトと各工程の処理は本番と同じものになる。

| 変えたこと | 中身 |
|---|---|
| LLM の工程を1組で回す | P1〜P5・P6A・P6 を `LLM: Build` → HTTP → `LLM: Parse` の1組で回す。HTTP は提供元ごとに1つ（`LLM: Gemini`・`LLM: OpenAI`・`LLM: OpenAI Image`）。工程は `json.llmStep` で持つ |
| 分岐を1か所に集める | 各 Code が `json.route` に行き先を書き、`Route`（Switch）が振り分ける。行き先は `ROUTES`。どれにも当たらない値は fallback の出力から `Usage: Rows` へ行き、使用量を書いてから止める |
| API使用量は1回で書く | §4 |
| 下書き保存を1組にする | 通常（画像エラー）と中断（アップロード失敗）の両方が `Draft: To File` → `Draft: Write` → `Draft: Saved` を通る |
| キューは1記事ずつ読み直す | §3 |
| 本番のノード名での参照 | 取り込んだコードの `$('Build P2 Request')` などは、`NODE_MAP` で同じ役目のノード（`LLM: Build` など）を読む |

## 2. 本番から外したもの（設計側の判断、2026-12-02）
| 外したもの | 本番のノード | 代わり・起きること |
|---|---|---|
| キュー確保の再確認（確保の後と書き戻しの前） | Queue: Reread・Confirm Claim・Final Recheck・Check Final | §3 の方式で代える。確保の直前の照合（Queue: Recheck・Check Claim）は残す |
| API使用量シートの自動作成と見出し書き込み | Usage: Ensure Sheet・Sheet Ready・New Sheet?・Header・Header Write | シートは本番にもうある |
| 実行結果の読み返し | Queue: Result Read・Run Result・Run: Check | 結果（`shamanRun`）は、`Queue: Pick` が終わるときに、読み直したキューから作って Webhook の応答で返す（§6 の6） |
| 参考画像フォルダーの探索 | P6: Find IMG Root・Verify IMG Root・Find Image Folder・Check Image Folder・Has Image Folder? | フォルダー ID は `config/image_folders.json` に持つ。§5 |
| 行のループ | Loop Over Items | §3（記事ごとにキューを読み直す） |

## 3. キューの行の扱い
**本番の方式**：最初に1回だけキューを読み、選んだ行を Loop で順に処理する。確保と書き戻しの直前に読み直して照合する（6 ノード）。

**Lean の方式**（列は増やさない）：
1. **記事ごとに読み直して、すぐ確保する。** 1記事を終えると `Discord: Notify Success` から `Queue: Read` に戻り、`Queue: Pick` が今のキューから1行だけを選び、`Queue: Claim` が確保する。読んでから確保までは、同じ実行の中の数ノードだけになる。本番は、最初に読んだ一覧で何記事も続けて処理していた（1記事は数十分かかる）。
2. **確保の直前に読み直して照合する。** `Queue: Recheck` がキューを読み直し、`Map Variables` が本番の `Queue: Check Claim` のコードで、選んだ行の SITE_ID・KEYWORD が同じで、STATUS がまだ確保できる値（`待機中`・`画像エラー`。再開ならその行）かを確かめる。さらに、STATUS が選んだときと完全に同じかを確かめる（`待機中` ⇄ `画像エラー` の変化も止める。P1 から作るか、途中保存から再開するかを、古い STATUS で選ばないため）。違えば、本番と同じく止める（別の実行が確保した・人が変えた・行が動いた）。
3. **この実行で扱った行は選ばない。** `実行ID` がこの実行の ID の行を除く。画像エラーで終えた行を、同じ実行の中で拾い直さない。
4. **書き戻しは行番号ではなく、確保のときに書いた値で行を探す。** 確保のときに `開始日時` に `pipelineStartedAt`（ミリ秒まで入る日時の文字列）を書き、`Queue: Update` はこの列が一致する行に書く（`matchingColumns`）。
   - 書き込みは `cellFormat: RAW` なので、文字列のまま残り、日付の値に変わらない。
   - 行が挿入・移動されても、同じ行に書く。
   - 別の実行が行を確保し直していれば、`開始日時` が変わっているので書かない（0 件になる）。
   - 書けた行が1行でなければ、`Usage: Rows` が止める（本番の Queue: Update Check と同じ検査）。

**同時実行の前提**：luna の n8n は、本番の実行（Webhook・定期実行で起動したもの）を1件ずつしか動かさない。
- 設定は `N8N_CONCURRENCY_PRODUCTION_LIMIT=1` で、配備のたびに `deploy-shaman-n8n.yml` の「本番の同時実行を1件に制限していることを確認」が n8n の LaunchDaemon の設定を読んで確かめている（1 でなければ配備を止める）。記録は [ARBW #154](https://github.com/TomomasaSekino/ARBW/issues/154) と [RCAO 正本 §7.1](https://github.com/TomomasaSekino/RCAO/blob/main/docs/CONCEPT_AND_DECISIONS_20261126.md) にもある。上限を超えた実行は待ち行列に入る（[n8n concurrency control](https://docs.n8n.io/hosting/scaling/concurrency-control/)）。
- そのため、Webhook と Schedule の実行が同時に確保することはない。
- ただし、エディターからの手動実行には、この上限が効かない。エディターから手動で動かすときは、ほかの実行が止まっているときに限る。

**守れないこと**：人が、確保から書き戻しまでの間に、その行の `開始日時` を書き換えた場合は、書き戻しが 0 件になって止まる（誤った行には書かない）。

## 4. API使用量の記録
- `LLM: Parse` が、API の応答ごとに1行を作り、`json.usageRows` にためる。API が失敗したときも行を作る。
- 記事の終わりに、`Usage: Rows` → `Usage: Write`（追記1回）で書く。通る経路は2つある。
  - 成功：`Queue: Update` のあと。
  - 失敗：Route の `fail` と fallback。
- `Run: End` が `Usage: Write` の結果（エラー・空の応答・件数の不一致）を確かめる。
  - 記事が成功していれば、実行は止めず、成功の通知に警告（WP 投稿 ID と、行が残っている実行の ID）を出す。
  - 記事が失敗していれば、元のエラー・使用量の失敗・WP 投稿 ID をまとめて例外にする。Error Trigger から Discord に通知される。

**記録されないとき・復旧のしかた**

| 場合 | 記録されるもの | 復旧 |
|---|---|---|
| `Queue: Pick`・`Queue: Claim`・`Queue: Start` で止まる | API を呼ぶ前なので、記録するものが無い | 不要 |
| `Article: Finish`・`Route` などで、予期しない例外が出る | その記事の行は書かれない | 実行データは成功・失敗とも保存する（`saveDataErrorExecution: all`）。最後の `LLM: Parse` の出力の `usageRows` から、手で追記する |
| `Usage: Write` が失敗する | 書かれない | 上の通知にある実行の `Usage: Rows` の出力から、手で追記する |
| n8n のプロセスが落ちる・実行が打ち切られる | その記事の行は書かれない | 途中経過は保存していない（`saveExecutionProgress` は既定のまま）。実行データにも残らないので、各 API の提供元の利用画面で確かめる |

## 5. 参考画像
- `config/image_folders.json` にフォルダー ID が無いサイトは、一覧もダウンロードも通らない。「参照画像なし（フォルダ無し）」で進む。
- `P6: List Reference Images` は、1回の検索で次の2つを取る。
  - フォルダーそのもの（共有ルート `SHAMAN/IMG` の下にある、サイト名のフォルダー）
  - その中の画像
- フォルダーそのものが一覧に無ければ、`SHAMAN_DRIVE_IMG_ACCESS_LOST` で止める。共有が外れた場合と、ID が違う場合がこれにあたる。フォルダーが空なだけの場合とは区別する。
- 画像が0枚なら、ダウンロードを通らずに進む。
- 1枚ずつダウンロードし、1枚でも失敗・形式違いがあれば止める（本番と同じ扱い）。
- 記事のデータは item で持ち回る（`P6: References` の出力 → `list` → `download` の各 item）。`P6: References` は、直前に通った Route の実行の、その経路の出力だけを読む。最初の `refs` の出力を後から読まない（n8n の runIndex -1 はノードの最後の実行を指し、その実行に `refs` の出力は無い）。
- 送り先の検査（本番の `WP: Validate Upload Target`）は、`WP: Prepare Media` の中で、アップロードの直前に行う。途中保存から再開した記事も、保存された値で確かめる。

## 6. 切り替え（PR-B、2026-12-04）
1. **取り込み**：本番の工程の改修（#118 など）は、`generate_workflows.py` の工程を直し、`python generate_workflows_lean.py` を流し直せば入る。ノードを増やす改修だけは、`generate_workflows_lean.py` を直す。どちらの JSON も生成し直してコミットする。
2. **生成 JSON の完全一致**：CI（`ci.yml`）と配備（`deploy-shaman-n8n.yml`）が、両方の生成スクリプトを流し直し、`workflows/` に差分が無いことを見る。
3. **実機の試験**：§7。
4. **キューの保証**：確保の直前の照合（§3 の2）。`開始日時` のキーは、実機の試験で行ごとに別の値だった（§7）。同時に確保しないことは、n8n の同時実行の上限（1）による（§3）。
5. **配備**：`deploy-shaman-n8n.yml` の本番の配備が `SHAMAN_Lean.json` を `--mode production` で配備する。名前が `SHAMAN` なので、前の本番の Workflow を同じ ID のまま上書きする。試験に使った別の Workflow（`SHAMAN Lean`）は、配備のときに公開を止める（`--unpublish-retired`。削除しない。実行の履歴は残る）。
6. **Actions**：「SHAMAN | n8n Workflow実行」の `production` が、この Workflow を動かす。試験用の `lean`・`lean_rows`・Issue の `/shaman-lean` は無くした。
7. **止まった行の再開**（`recover_execution`、[RUN_FROM_ACTIONS.md](RUN_FROM_ACTIONS.md) §5）：本番の `Filter Rows`・`Queue: Check Claim` のコードを `Queue: Pick`・`Map Variables` が取り込むので、同じ条件（STATUS「処理中」・実行ID がその実行・WP_POST_ID が空の行だけ）で拾う。`run_shaman_workflow.py` の確かめは、実行の組み方で分ける。
   - この Workflow の実行（`Route` が動いている）：名前に WP を含むノードが動いていない、かつ、最後の `Route` が WordPress へ送る行き先（`upload`・`post`）に出していない。どの工程も `Route` から何度も動くので、ノードのつながりでは決めない。
   - 前の本番の実行：前と同じ（WordPress のノードと、その先のノードが動いていない）。
   - 試験に使った `SHAMAN Lean` の実行（行46 の実行 4335）も、同じ確かめ方で再開できる。

## 7. 実機試験の結果（2026-12-03、本番のキュー、下書きのみ）
試験用の別の Workflow（`SHAMAN Lean`）で、本番のキューの行を指定して流した。

| 試験 | 行 | 実行 | 結果 |
|---|---|---|---|
| L2 画像あり | 45 | 4334 | 完了。WP 2065、96%（15,914字/6枚）。使用量 14 行（P1×2 を含む）を記事の終わりに1回で追記 |
| L3 複数記事（1回目） | 46・47 | 4335 | 行46 の P1 が2回とも Google 検索の情報源なしで `SHAMAN_RUN_NG`（前の本番と同じ仕組み。前の本番の実行 3990・行41 も同じ Parse Research で止まっている）。行46 は「処理中」のまま、行47 は未処理。Lean の不具合ではない |
| L3 複数記事（やり直し） | 47・48 | 4337 | 両方完了（WP 2072 96% 15,772字/6枚、WP 2079 95% 11,939字/6枚）。使用量は行ごとに分かれ、`開始日時` は別の値、指定していない行49 は触られていない |

- 有償の呼び出し：合計 40 回、約 $4.0（文章 $0.4〜0.6/記事、画像 約 $0.13/枚）。
- 行41・46 は「処理中」のまま。P1 の修正（#118・#134）のあとに、`recover_execution`（実行 3990・4335）で戻す。

**実機で流していないもの（設計側の判断：単体試験を証拠に受け入れる）**

| 場合 | 実機で流さない理由 | 単体試験 |
|---|---|---|
| L1 画像なしの記事 | キューのシートを書き換える手段が無く、条件を作れない | `lean-engine.test.js`「画像なしの記事（IMAGE_TRIGGER が TRUE でない）は、P5 のあと参考画像を通らずに投稿へ」 |
| L4 画像エラーの行の、途中保存からの再開 | 同上 | `lean-engine.test.js`「画像エラーの行は途中保存を読む」「読めたら参考画像の読み込みから再開する」「途中保存を読めなければ「エラー」で終える」 |
| 参考画像が0枚・フォルダー ID が無い | 今の設定では起きない | `lean-engine.test.js`「フォルダー ID が無ければ、一覧もダウンロードも通らずに P6A へ」、`test_reference_images_skip_download_when_not_needed` |
| P6 の作り直し（429 など） | 入力で起こせない | `lean-engine.test.js`「P6 の 429 は、待ってから作り直す（Route の wait）」、`p6-images.test.js`「429・5xx・通信エラーは作り直す…」 |
| Sheets・HTTP の障害 | 同上 | `lean-engine.test.js`「API の失敗は fail へ…」「書き戻せなければ、使用量は書いてから止める」「使用量を書けなければ、止めずに通知に出す」「失敗の記事で使用量も書けなければ、両方を出して止める」 |
| L5 同時起動 | Actions の runner が1本で、2件を同時に n8n に届けられない | n8n の `N8N_CONCURRENCY_PRODUCTION_LIMIT=1` を、配備のたびに `deploy-shaman-n8n.yml` が確かめる（§3） |

## 8. 切り戻し
この切り替えの PR を revert する PR を1本出し、オーナーがマージする。配備が、前の本番（`SHAMAN_Workflow.json`）を同じ `SHAMAN` の Workflow に上書きして公開する（名前・ID・Webhook・予定の実行は同じ）。前の本番の生成とテストは残してあるので、ほかに作業は無い。キューの行・下書き・API使用量は、どちらの Workflow でも同じ形で読み書きする。

## 本番 P1：OpenAI 検索強制（site-a.example）
- Deep Research専用プロンプト `prompts/p1_deep_research.md` は原文を保存し、現在の本番では使わない。
- #134 Bの方式：Responses API、`gpt-6.2-sol`、reasoning medium、web_search、tool_choice=required、最大20ツール呼び出し・16,000出力トークン、store=false、同期POST 1回。既存P1_PROMPTの検索先表記をWeb検索にし、OPTION1を反映する。他サイトは従来のP1を維持。
- 実際の検索・引用・5見出しが必須。URLは内部証跡、下流にはサイト名のみ。エラー時は使用量と詳細を記録して停止。自動再生成なし。
- 39ノード（状態取得GETを撤去）。P2以降・試験用SHAMAN: Prompt Evalは変更しない。
- 1件評価コマンド・既存使用量記録は維持する。追加の有償評価は行わない。


## S02：RCAO 外部入力・処理種別ゲート

- 現行の `SHAMAN` に内部サブワークフロー入口 `R3: Input`（executeWorkflowTrigger 1.1、passthrough）を1ノード追加。外部Webhook・新規Workflow・Credential・記事キュー列は追加しない。既存の定時・Webhook経路はP1から開始する。
- RCAOの中継WFは登録済みのSHAMANをExecute Workflow（waitForSubWorkflow=true）で呼ぶ。入力は `requestId`（UUID）、`siteId`（サイト登録）、`processType`（new/rewrite）、`keyword`、`option1`、`knowledge`（既定6見出し）と、rewriteの場合は正の整数 `targetWpPostId`、承認済み `rewritePlan`。`author`、`firstPerson` は任意。rewriteでは `imageTrigger` に真値（boolean true または文字列 `TRUE`）が必須で、省略・false・`FALSE`・不正値は有料工程の前に入力エラーとする。newでは `imageTrigger` は引き続き任意。リクエストからモデル・投稿先URL・キュー行・工程を設定しない。
- `Queue: Pick` が内部入口だけを識別し、サイト登録を読んで入力を検査。正常ならP1を省略してP2へ渡し、P2〜P4を既存ノードで生成する。外部入力の品質ゲートNGは自動再生成せず失敗とする。使用量には行番号でなくrequestIdを記録し、既存の使用量書込を使う。
- S02ではP4で終了していたが、S03ではP5・P6・WordPress下書き作成まで継続する。結果の終端は既存IFの0番出力を使用し、外部入力ではキュー確保・更新とDiscord成功通知を通らない。予期しない実行例外・中断は親WFが失敗／要確認として扱い、自動再実行しない。
- RCAOのclaimによる重複防止は既存契約に従う。R06の接続・承認後に実機結合を行う。
- 単体・回帰試験は既存CIのPython/Nodeで検証。実際の親子WFの待機時間と戻り値の確認はRCAOとの結合試験で行う。無承認の有償試験・投稿はしない。


## S03：リライト下書き投稿

- P4の品質ゲート合格後に既存P5へ進み、rewriteでは必ず既存P6を流用し、newでは画像指定があれば既存P6を流用する。外部入力の画像計画・アップロード等の失敗はキュー用途中保存をせず、失敗結果を返す。既存の画像単位の再試行は維持する。
- 既存の `WP: Create Post` を共用。rewriteでは登録済みサイトの `GET /wp-json/wp/v2/posts/{targetWpPostId}` を実行し、ID・type=post・status=publish・アイキャッチ・カテゴリーを確認する。検査不合格ではPOSTしない。合格後、タイトル先頭に `【リライト】元記事ID {targetWpPostId} ` を付け、featured_media・categoriesをコピーし、コレクション `POST /wp-json/wp/v2/posts` にstatus=draftで新規作成。newではGETなしで通常の下書き作成。元記事更新・削除・公開は行わない。
- 戻り値は requestId/executionId/ok/draftPostId/draftLink/quality/error。成功は `stage: drafted`。投稿結果を確認できない場合は失敗・要確認として自動再実行しない。下書き作成が確認済みで使用量書込などが失敗した場合も、確認済み下書きIDを保持して二重投稿を防ぐ。
- 既存RouteのqueueWriteを使って通常記事だけQueue: Updateへ渡す。既存ノードは40のまま。S04の元記事反映、R06の連携、実際の有償生成・実WordPress下書き受入は本PRの対象外。


## S04：承認済み下書きの元記事反映

- 別WF `SHAMAN_Rewrite_Apply`（7ノード、生成元 `generate_workflows_rewrite_apply.py`）。既存本番生成WFの40ノードは変更しない。入口は Execute Workflow Trigger のみ。外部Webhook・独自定時・Credential追加なし。RCAOが公開承認済みの依頼を21:00 JSTにclaimして呼び出す。
- 入力は requestId（UUID）、siteId（サイト登録）、targetWpPostId、draftPostId（異なる正の整数）。認可・重複claim・元記事の承認時点ハッシュ照合はRCAOの責務。WordPressの送信先・認証・META_KEYは既存サイト設定と共通Credentialから決定する。
- 下書き・公開中元記事を context=edit で取得し、type=post、status、ID、下書きタイトルの印、raw本文・タイトル・メタ・カテゴリー・アイキャッチを検査。書込直前に両方を再読して相違があれば停止。元記事へのPOSTはタイトル（印除去）、content、対象metaのみ、featured_media、categoriesに限定し、slug/statusは送らない。
- 更新応答とGET読戻しで元記事のID/slug/link/statusおよび反映内容を照合。下書きが取得時から変化していないことを再確認して、DELETE（forceなし）でゴミ箱へ移す。trash応答を確認した場合のみok=true。HTTP失敗・不明応答・部分成功は自動再実行しない。元記事が既に下書きと同じ場合も部分成功の可能性があるため要確認で止める。
- 戻り値: requestId、executionId、siteId、targetWpPostId、draftPostId、ok、stage、updated（読戻しで反映確認）、trashed、updateAttempted、needsReview、targetLink、error。updateAttempted=trueでupdated=falseの場合は更新有無が未確定。updated=trueでtrashed=falseの場合は下書きを残した部分成功またはゴミ箱移動の応答不明。RCAOで実機履歴を確認し、自動再実行しない。
- WordPress REST標準の更新APIは比較交換（CAS）を保証しない。事前再読は競合窓を縮めるが、外部管理者が再読とPOSTの間に編集した場合の原子的競合防止は保証しない。RCAOの承認時点照合・単一claimと運用上の排他が前提。実際の公開反映はR08・T02と公開承認後のみ。
- 配備は既存owner mergeイベントの `--mode apply`。実際のWordPress更新・削除を伴う試験はCIでは実施しない。模擬HTTP応答による単体・異常系・回帰試験と、配備時の公開版読戻しを実施する。

### R06実機4828の投稿本文欠落修正（2026-12-08）
- 保存済み実行4828のP5後本文22,932文字、タイトル42文字、元記事GET成功、投稿用JSONを確認（[読取り証跡](https://github.com/TomomasaSekino/RCAO/actions/runs/47953778101)）。実機n8n 2.35.7の隔離DBで同一HTTPノードをGET→POSTの順に動かし、保存済みデータの送信をループバックで再現した。旧sendBody式ではPOSTのbodyが0バイト。sendBodyをtrueに固定、GETのjsonBodyを空オブジェクト、POSTを元のwpPostBodyとする修正で50,836バイトのJSONを受信し、保存済み投稿データと完全一致（[無課金実機再現](https://github.com/TomomasaSekino/RCAO/actions/runs/47954138755)）。
- GETには記事本文・タイトル・メタを送らない（空JSON {} のみ）。POST先・下書き状態・アイキャッチ・カテゴリー・通常投稿・S04は変更しない。40ノード維持。CIと本番配備前に実HTTPノードでGET→POSTと通常POSTのループバック試験を行う。外部API・実WordPressへの書込・再生成は行わない。

### 2026-12-09 12:04 決定によるノード統合
- WF README付箋を維持。実行グラフに直接隣接するCodeノード対がないため、再開経路で Route(refs) を介して隣接する Draft: Load と P6: References を同じ物理Codeノードに統合。Draft From Fileからの呼出では元の読込処理、それ以外では元の参考画像処理を実行する。Route出力・分岐・処理本体は変更しない。ARBW一覧を含め本番40ノードを維持。

## 2026-12-09 19:49 オーナー決定：新規記事のP4条件
新規記事はP3のHTMLからP5で除去するタイトルh1を除き、投稿時の共通 `articleStats` と同じタグ・空白除外・Unicode文字数で判定する。5000字未満は従来のP4、5000字以上はP3のHTMLをarticleHtmlに引き継ぎP5へ進む。P4呼出なしでもP5以降と投稿前リンク検査は従来どおり。R3の旧rewrite経路は削除せず従来のP4分岐を保持するが、RCAOは19:37決定により新しいR06修正経路へ変更する。ノード追加なし、WF README維持。
