# SHAMAN Credential 実機確認

旧接続確認 Workflow は廃止済み（[EVAL_WORKFLOW_CONSOLIDATION.md](EVAL_WORKFLOW_CONSOLIDATION.md)）。本書は Credential 名の正本として管理する。接続確認 Workflow を復活させるものではない。

## Credential 一覧

2026-12-01、luna の n8n 実機配備ログで確認。根拠：[SHAMAN #131 実機報告](https://github.com/TomomasaSekino/SHAMAN/issues/131#issuecomment-7301266265)、[SHAMAN | macOS n8n自動配備 run 46579081296](https://github.com/TomomasaSekino/SHAMAN/actions/runs/46579081296)。SHAMAN で解決するものだけを掲載する。

| 種類 | 実機の名前 | 解決対象 |
|---|---|---|
| `anthropicApi` | `Anthropic API` | test |
| `discordWebhookApi` | `SHAMAN / Discord Webhook` | production |
| `googleApi` | `Google / Sheets` | test / production |
| `googlePalmApi` | `Gemini API` | test / production |
| `httpBasicAuth` | `SHAMAN / WordPress / MultiSite` | test / production |
| `httpHeaderAuth` | `SHAMAN / Run Webhook` | test / production |
| `openAiApi` | `OpenAI API` | test / production |

実機名をコード・Workflow JSON・文書で共通に用いる。ID と値は本書に記載しない。ID の解決方式は [N8N_LUNA_MIGRATION_PLAN.md](N8N_LUNA_MIGRATION_PLAN.md) §2.2 を参照する。
