# 評価ワークフロー整理

2026-11-27 / Issue #121 / 設計変更反映（レビュー f6dc3aa）

## オーナー決定事項

- 新しい常設評価ワークフローを増やさず、既存の評価機能を統合・整理する。
- Connection Check は廃止する。今後の新規接続確認は臨時ワークフローで実施し、確認後に削除する。
- この整理を先行し、整理後の環境で R3 P2–P4 の方式成立性検証を仕切り直す。PR #120 の承認済みケースデータは保持する。R3 試験の自動リトライなし（通信再試行・品質不合格による再生成とも禁止）、API 最大3回の条件は維持する。通常評価のリトライは維持し、R3 専用の抑止は #120 再開時に実装する。

## 実装範囲

- Production と Prompt Eval の2本のみを常設する。
- P3 Sol / P4 Neon のリクエスト・HTTP・解析の組み立て関数を generate_workflows.py に集約し、本番と評価で共用する。受け入れ条件は整理前後の SHAMAN_Workflow.json が1バイトも変わらないこと。プロンプト、API リクエスト、解析、品質ゲート、運用条件は変更しない。
- Prompt Eval に OpenAI Eval / Gemini 4 Eval を統合し、モデル名の接頭辞により共通のAPI経路を選択する。P3はgpt-/gemini-の2経路、P4はgpt-/gemini-/claude-の3経路。既定はP3 Sol、P4 Neon。P3のClaude経路は追加しない。旧版との互換分岐は撤廃する。ステップ別実行、結果ID連結、評価シート、ログを再利用する。
- OpenAI Eval、Gemini 4 Eval、P1 v2 Research Comparison、Connection Check を廃止する。保存済み評価履歴・luna の結果ファイルは保持する。
- 生成器、生成JSON、配備、Actions、コメント起動、テスト、関連文書の整合を取る。旧WFを再配備しない。Actions の既定値は workflow=test、eval_step=WP（WordPress 認証の GET のみ、LLM 呼び出しなし）とする。
- 統合版の配備成功後、配備ジョブで旧4本（shaman_openai_eval、shaman_gemini4_eval、shaman_p1_v2_eval、shaman_connection_check）をn8nの全Workflow一覧から完全一致の名前で解決し、実IDと名前・activeを照合のうえ公開停止（POST /workflows/{id}/unpublish）する。同名が複数なら全件変更前に停止する。404 は対象不存在として成功とする。停止後に読み戻して非公開を確認し、各対象について SHAMAN_RETIRED_UNPUBLISHED / SHAMAN_RETIRED_INACTIVE / SHAMAN_RETIRED_ABSENT のいずれか1行を出力する。JSON内部IDは実IDとして使用しない（#121の配備後修正）。Workflow・n8n実行履歴・評価シート・luna保存済み結果は削除しない。

## 実装順序と受け入れ条件

1. (a) 組み立て関数の移動。本番 JSON の差分ゼロを確認する。
2. (b) Prompt Eval のモデル別経路を統合する。
3. (c) 不要な実装を削除し、配備時の旧WF公開停止を実装する。
4. (d) 関連文書を更新する。

有償APIは呼ばず、構造・回帰試験とCIで確認する。実機の公開停止はオーナーのmainマージ後の配備でのみ行う。実機削除は行わない。

## 状態

実装(a)のレビュー合格後、(b)の指摘修正および(c)(d)を実装。最終CIと設計側レビュー・オーナー承認を経てマージする。実機の公開停止は未実施。

## 廃止した比較試験の記録と再利用

旧 OpenAI / Gemini 4 の比較入力は評価シートに残る。再評価は Actions の `workflow=test` で次を指定する（回数は3を比較の基準とし、実行はオーナー承認後）。旧 Issue #109/#112 のコメント起動は廃止。

| 工程 | モデル | 入力結果ID | 基準結果ID |
|---|---|---|---|
| P3 | gpt-6.2-sol / gemini-4-hydrogen | R33-2 | R34-1 |
| P4 | gpt-6.2-sol / gpt-6.2-astra / gemini-4-neon | R34-1 | R35-1 |
| P4（Sol連結） | gemini-4-neon | R1379-1 | なし |

入力が異なる連結試験と単独P4試験を同一入力比較として扱わない。品質は見出し一致、品質ゲート、事実精度、使用量、所要時間を比較する。OpenAIの応答はResponses APIの本文のみを解析し、経路固有の処理ハッシュを残す。

P1 v2独立比較は廃止する。過去の5段階調査（検索意図、調査、査読、追加調査、統合）の保存済みJSON/Markdownは `~/Library/Application Support/SHAMAN/p1-v2-results/` に保持する。過去のActions Artifactは既存の保存期限に従う。

接続確認は常設せず、必要時のみ臨時Workflowを使用する。認証情報は従来どおりn8n Credentialだけに保管し、IDは配備時に種類・名前で解決する（`credential:list` が必要）。新規の臨時確認は本番キューや公開記事を書き換えない。詳細な旧実装・設計はGit履歴を参照する。
