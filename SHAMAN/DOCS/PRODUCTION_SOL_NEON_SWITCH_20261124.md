# SHAMAN P3 Sol / P4 Neon 本番切替（2026-11-24）

## 範囲
- P1: `gemini-3.1-pro-preview` を維持。P2・P5・P6A・P6も変更しない。
- P3: `gpt-6.2-sol`（OpenAI Responses API、`reasoning.effort=medium`、`store=false`）。
- P4: `gemini-4-neon`（Gemini generateContent、`maxOutputTokens=65536`）。
- プロンプト本文、P4の見出し・文章量・リンク検査、1回修復、使用量記録、記事キューとWordPress投稿は維持。
- 本番Workflowに限って通信を切り替える。Prompt Eval / OpenAI Eval / Gemini 4 Evalを変更しない。
- 旧P3 HTTPノード名 `Gemini: Generate Content` と旧P4 HTTPノード名 `Claude: Strengthen Content` は既存のusage/接続参照保護のために残す。ノード名はモデルを意味しない。

## 根拠と限界
- P3 Sol 単独評価3/3成功、P4 Neon単独評価3/3成功。
- 連結試験: n8n実行1398、入力 `R1379-1`、出力 `R1398-1〜3`。3/3成功、見出し一致、品質ゲート全件問題なし、再試行なし。
- 見込み: 現行P3 Gemini＋P4 Opus比、API費用約57%削減・処理時間約30%短縮。現行の1回と新構成3回の試験結果であり、本番全記事での保証ではない。
- 根拠として利用したP1ナレッジ自体の妥当性は本モデル切替評価の対象外。

## マージ前の確認
1. GitHub CI: pytest / unittest / Node.js Jest / Workflow JSON再生成一致 / Secret検査が全成功。
2. 生成済み本番JSONを確認。P1はGemini、P3はOpenAI Responses（OpenAI Credential）、P4はGemini generateContent（Google Credential）で、両HTTPノードの応答は直接パーサーへ渡す。
3. P4品質ゲートと使用量記録が、名称を変えずに従来の接続で動くことを確認。
4. オーナーによるレビュー・マージが完了するまで本番へ配備しない。

## マージ後
- 既存のmainマージ→luna配備Actionsで本番Workflowを更新する。実機結果をログに保存。
- 最初の本番記事でP3/P4モデル・HTTP・使用量・生成品質とWordPressへの下書き/投稿結果を確認する。新規Actionsの手動起動や試験記事の無断公開はしない。
- 配備が失敗した場合は、エラーを確認して追加PRで修正する。既存の成功済みバージョンへ復元するときもPRとCIを通す。

## ロールバック
- `generate_workflows.py` の本番専用 `applyProductionSolNeon` 呼出しを外してWorkflowを再生成すれば、P3 Gemini Pro / P4 Opusの従来構成へ戻せる。
- ロールバックもオーナー承認・PR・CI・mainへのマージ・配備Actionsを経由する。

## 本番P3/P4失敗時の再現手順
- 2026-11-27 の統合後は Prompt Eval（Actions の `test`）の既定モデルが本番Sol/Neonとなる。
- P3で失敗した場合: Actions「SHAMAN | n8n Workflow実行」で `workflow=test`、`eval_step=P3`、`eval_model=gpt-6.2-sol`、`eval_input_execution=<失敗した本番n8n実行ID>` を指定する。Prompt Evalが、本番の「Parse Outline」出力を取り込み、P3入力を再現する。
- P4で失敗した場合: 同じActionsで `workflow=test`、`eval_step=P4`、`eval_model=gemini-4-neon`、`eval_input_execution=<失敗した本番n8n実行ID>` を指定する。Prompt Evalが、本番の「Parse Content」出力を取り込み、P4入力を再現する。
- `eval_input_id` は同時指定しない。初回取り込みで「評価データ」に作成される `R<評価実行ID>-0` を、再実行時は `eval_input_id` に指定できる。
- 本番実行データが保存されていない、または対象の前工程まで到達していない場合、取り込みは失敗する。評価用Workflowは本番への記事投稿を行わない。結果は試験用スプレッドシートの「評価結果」「評価ログ」「評価データ」で確認する。
- 生成時は `python3 generate_workflows.py` を実行する。本番と統合版Prompt Evalの2本だけを共通生成関数で生成する。
