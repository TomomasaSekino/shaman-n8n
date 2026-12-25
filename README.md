# SHAMAN: an article drafting pipeline on n8n

SHAMAN turns a keyword from a queue into a WordPress draft: research, outline, body text, images and metadata. It runs every day at 06:00 JST on a self-hosted n8n server and handles two sites. New articles are saved as drafts only. Publishing is a manual step.

This is a personal project. The public copy is a snapshot of a private repository. Prompt texts and article data are left out, and site names and IDs are replaced with samples.

## How it works

```mermaid
flowchart LR
    Q["Google Sheets<br/>keyword queue"] --> R["Research<br/>web search"]
    R --> O["Outline"]
    O --> B["Body text"]
    B --> E["Expand<br/>if too short"]
    E --> M["Metadata<br/>and images"]
    M --> W["WordPress<br/>draft"]
    W --> N["Discord<br/>notice"]
```

| Step | Model |
|---|---|
| Research | GPT-6.2 Sol or Gemini 3.1 Pro, depending on the site |
| Outline | Gemini 3.5 Flash-Lite |
| Body text | GPT-6.2 Sol |
| Expansion, only under 5,000 characters | Gemini 4 Neon |
| Metadata | Gemini 3.1 Flash-Lite |
| Image planning | Gemini 3.8 Flash |
| Images | gpt-image-2 |

## Design decisions

- **No sources, no article.** The research step must return real search results. If it does not, the run stops.
- **Links come from a list, not from the model.** Before posting, every link is checked against the site's own articles and the research sources. Any other link is removed and its text stays.
- **One queue row, one owner.** A row is checked again just before it is claimed. Results are written back by the claim time, not by row number, so a moved row is still safe.
- **An image error does not waste the text.** Finished work is saved, and the next run resumes from the images.
- **Every API call is recorded.** Failed calls are logged too, so the cost of an article can be traced.
- **Monitoring runs outside n8n.** A separate process checks every five minutes. It retries a failed run once, and only if nothing was sent to WordPress.
- **Generated files must match their source.** Python generates the workflow files, and CI fails if a committed file differs.

## Results

| Item | Result | Date |
|---|---|---|
| Workflow size | 127 nodes reduced to 40 | Dec 2026 |
| Model change for body and expansion | About 57% lower API cost and 30% less time, estimated from 1 run before and 3 after | Nov 2026 |
| Automated tests | More than 1,100 Python and JavaScript tests in the public copy | Dec 2026 |

## How it was built

I own the requirements and the final decisions. AI agents (ChatGPT and Claude Code) write the code and review each other's work through pull requests. The documents are in Japanese.

## Repository

- `SHAMAN/generate_workflows_lean.py`: generates the production workflow
- `SHAMAN/workflows/`: generated n8n workflows
- `SHAMAN/node_tests/`: tests for the JavaScript inside the workflow
- `SHAMAN/tools/luna/`: deployment, run and monitoring scripts
- `SHAMAN/DOCS/`: design documents and operation guides

The code does not run by itself. It needs an n8n server, Google Sheets, WordPress, API accounts and your own prompts. GitHub Actions is disabled in the public copy. No license is granted, so please ask before reusing the code.

---

# 日本語

SHAMANは、キューに入れたキーワードから、WordPressの記事の下書きを作るパイプラインです。調査、構成、本文、画像、メタ情報までを、自宅のn8nで毎日6:00に実行します。新規記事は下書きの保存までで、公開は人が行います。

個人プロジェクトです。公開版は非公開リポジトリの写しで、プロンプトの本文と記事のデータは含めず、サイト名とIDは見本に置き換えています。

## 設計で決めたこと

- **情報源がなければ記事を作らない**：調査で実際の検索結果が得られなければ、そこで止める。
- **リンクはAIに作らせない**：投稿前に、自サイトの記事と調査の情報源に照合する。一致しないリンクは外し、文字だけを残す。
- **キューの1行を二重に処理しない**：確保の直前に読み直す。書き戻しは行番号ではなく確保した時刻で探すので、行が動いても安全。
- **画像の失敗で本文を無駄にしない**：途中までの結果を保存し、次は画像から再開する。
- **API呼び出しをすべて記録する**：失敗した呼び出しも残し、記事ごとの費用を追えるようにする。
- **監視はn8nの外で動かす**：5分おきに確認する。再実行は1回だけで、WordPressに何も送っていない場合に限る。
- **生成したファイルを元と一致させる**：WorkflowはPythonで生成し、差があればCIが失敗する。

## 設計資料

- [本番Workflowの作り](SHAMAN/DOCS/SHAMAN_LEAN.md)
- [毎日の実行と監視](SHAMAN/DOCS/UNATTENDED_OPERATION.md)
- [記事キューの設計](SHAMAN/DOCS/QUEUE_GOOGLE_SHEETS_DESIGN.md)
- [プロンプトの評価方法](SHAMAN/DOCS/PROMPT_EVAL_DESIGN.md)
