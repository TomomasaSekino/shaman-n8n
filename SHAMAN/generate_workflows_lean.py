"""SHAMAN の本番 Workflow（40 ノード以内。DOCS/SHAMAN_LEAN.md）を作る。

前の本番（generate_workflows.buildWorkflow → SHAMAN_Workflow.json）を組み直したもの。前の本番は、切り戻しのために
生成とテストを残す（配備はしない）。

本番の生成スクリプト・プロンプト・試験は変えない。各工程のコード（Build・Parse など）は、本番が生成した
ノードのコードをそのまま関数として取り込む。そのため、本番の工程の中身を直せば（例 #118）、このスクリプトを
流し直すだけでコピーにも入る。変えるのはノードの組み方だけである。

組み方（DOCS/SHAMAN_LEAN.md）：
- LLM の工程（P1〜P5・P6A・P6）は、LLM: Build → HTTP（提供元ごとに 1 つ）→ LLM: Parse の 1 組で回す。
- 分岐は Route（Switch）1 つに集める。各 Code は json.route に行き先を書く。
- API使用量は工程ごとに書かず、item の usageRows にためて、記事の終わり（成功・失敗とも）に 1 回だけ追記する。
- 下書きの保存（通常・アップロード中断）は 1 組のノードを通す。

本番から外したもの（設計側の判断、2026-12-02）：キュー確保の再確認（Recheck・Reread）、API使用量シートの
自動作成と見出し書き込み、実行結果の読み返し（Run Result・Run: Check）、参考画像フォルダーの探索
（フォルダー ID は config/image_folders.json に持つ）。キューの行は、記事ごとに読み直してすぐ確保し、
書き戻しは確保のときに書いた開始日時の一致で行を探す（DOCS/SHAMAN_LEAN.md §3）。
"""
import copy
import json
import os

import generate_workflows as gw
import p1_openai_search as search

FILENAME = 'SHAMAN_Lean.json'
# 前の本番と同じ名前・ID・Webhook パス。配備は同じ n8n の Workflow を上書きし、実行の履歴を引き継ぐ。
WORKFLOW_ID = 'shaman'
WORKFLOW_NAME = 'SHAMAN'
WEBHOOK_PATH = 'blog-pipeline-upload'
IMAGE_FOLDERS_PATH = os.path.join(gw.BASE, 'config', 'image_folders.json')

# Route の行き先。順番が Switch の出力の番号になる。
ROUTES = (
    ('build', 'LLM: Build'),
    ('gemini', 'LLM: Gemini'),
    ('openai', 'LLM: OpenAI'),
    ('image', 'LLM: OpenAI Image'),
    ('wait', 'LLM: Wait'),
    ('refs', 'P6: References'),
    ('list', 'P6: List Reference Images'),
    ('download', 'P6: Download Reference Images'),
    ('upload', 'WP: Prepare Media'),
    ('post', 'WP: Create Post'),
    ('readDraft', 'Read Draft'),
    ('saveDraft', 'Draft: To File'),
    ('finish', 'Article: Finish'),
    ('fail', 'Usage: Rows'),
    ('queue', 'Daily: Idle?'),
    ('externalDone', 'Usage: Rows'),
    ('externalResult', 'Daily: Idle?'),
    ('notify', 'Discord: Notify Success'),
    ('queueWrite', 'Queue: Update'),
    ('arbw', 'ARBW: Article List'),
)
ROUTE_INDEX = {r: i for i, (r, _) in enumerate(ROUTES)}
# 確保のときに行へ書き、書き戻しで行を探す列（値は Map Variables の pipelineStartedAt。RAW で書くので文字のまま残る）。
CLAIM_KEY_COL = '開始日時\n【自動】'
RUN_ID_COL = '実行ID\n【自動】'

# 工程ごとの、本番の Build・Parse ノードと、使う HTTP（Route の行き先）。
STEPS = {
    'P1': ('Build P1 Request', 'Parse Research', 'gemini'),
    'P2': ('Build P2 Request', 'Parse Outline', 'gemini'),
    'P3': ('Build P3 Request', 'Parse Content', 'openai'),
    'P4': ('Build P4 Request', 'Parse Strengthened', 'gemini'),
    'P5': ('Build P5 Request', 'Parse Meta + Extract Title', 'gemini'),
    'P6A': ('Build Section Analysis Request', 'Parse Section Plan', 'gemini'),
    'P6': ('Build Image Requests', 'Collect Generated Images', 'image'),
}
HTTP_NODES = {'gemini': 'LLM: Gemini', 'openai': 'LLM: OpenAI', 'image': 'LLM: OpenAI Image'}

# 本番のコードが $('…') で読むノードの、コピーでの読み先（ノード名, 出力の番号）。ここに無い名前はそのまま読む。
NODE_MAP = {
    **{build: ('LLM: Build', 0) for build, _, _ in STEPS.values()},
    'P6: Retry Wait': ('LLM: Wait', 0),
    'P6: Images Ready': ('LLM: Parse', 0),
    'Read Reference Images': ('P6: References', 0),
    'Build WP Post': ('Route', ROUTE_INDEX['post']),
}


def load_image_folders(path=IMAGE_FOLDERS_PATH):
    with open(path, encoding='utf-8') as f:
        folders = json.load(f)
    for site, folder in folders.items():
        if not gw.SITE_ID_RE.match(site) or not isinstance(folder, str) or not gw.IMG_FOLDER_RE.match(folder):
            raise ValueError('image_folders.json の値が不正です: ' + repr(site))
    return folders


# ── 本番のコードを関数として取り込む ─────────────────────────────────────
SHIM_JS = r"""
// 本番の各工程のコードを、そのまま関数として呼ぶための準備。
// $input と $ を引数で差し替える。本番のノード名で読むと、このコピーで同じ役目をするノードを読む（__NODE_MAP）。
const __NODE_MAP = __MAP__;
function __input(list) {
  return { all: () => list, first: () => list[0], last: () => list[list.length - 1], item: list[0] };
}
function __ref(name) {
  const m = __NODE_MAP[name];
  if (!m) return $(name);
  const node = $(m[0]), out = m[1];
  return {
    get isExecuted() { return node.isExecuted; },
    first: (o, r) => node.first(out, r === undefined ? -1 : r),
    all: (o, r) => node.all(out, r === undefined ? -1 : r),
  };
}
function __fail(data, e) {
  const msg = String((e && e.message) || e);
  return { json: Object.assign({}, data, { route: 'fail', fatalError: msg }) };
}
"""


def prod_nodes():
    prod = gw.buildWorkflow()
    return prod, {n['name']: n for n in prod['nodes']}


def as_function(fname, node):
    """本番の Code ノードの中身を `async function fname($input, $) { ... }` にする。"""
    body = gw.code_body(node['parameters']['jsCode'])
    return 'async function ' + fname + '($input, $) {\n' + body + '\n}\n'


def fn_name(node_name):
    return 'f_' + ''.join(c if c.isalnum() else '_' for c in node_name)


def functions(by_name, names):
    return ''.join(as_function(fn_name(n), by_name[n]) for n in names)


def call(node_name, items_expr):
    return 'await ' + fn_name(node_name) + '.call(this, __input(' + items_expr + '), __ref)'


def shim():
    return SHIM_JS.replace('__MAP__', json.dumps(NODE_MAP, ensure_ascii=False))


# 投稿の準備（Build WP Post → WP: Validate Post Target）。P6 を使わない記事と、画像を上げた記事で使う。
def post_lines():
    return [
        'async function preparePost(list) {',
        '  const built = ' + call('Build WP Post', 'list') + ';',
        "  const checked = await f_WP__Validate_Post_Target.call(this, __input(built), __ref);",
        "  return checked.map(it => {",
        "    const d = it.json;",
        "    if (!d.r3External) return it;",
        "    if (!['new', 'rewrite'].includes(d.processType)) throw new Error('R3_INVALID_PROCESS_TYPE');",
        "    if (d.processType === 'rewrite' && (!Number.isSafeInteger(d.targetWpPostId) || d.targetWpPostId <= 0)) throw new Error('R3_INVALID_TARGET');",
        "    return { json: Object.assign({}, d, { r3Lookup: d.processType === 'rewrite' }) };",
        "  });",
        '}',
    ]


# 途中保存（本番の P6: Save Article と P6: Upload Abort）。draftAbort が true なら、保存のあとに実行を止める。
def draft_lines():
    return [
        'async function saveDraft(list, abort) {',
        "  if (list[0].json.r3External) {",
        "    const d = list[0].json;",
        "    return [__fail(d, 'R3_IMAGE_FAILED: ' + (d.batchUploadError || d.p6Status || 'unknown'))];",
        "  }",
        '  const out = await (abort ? ' + fn_name('P6: Upload Abort') + ' : ' + fn_name('P6: Save Article')
        + ').call(this, __input(list), __ref);',
        "  return out.map(it => ({ json: Object.assign({}, it.json, { route: 'saveDraft', draftAbort: abort }) }));",
        '}',
    ]


def build_js(by_name):
    builds = [b for b, _, _ in STEPS.values()]
    providers = {step: p for step, (_, _, p) in STEPS.items()}
    return '\n'.join([
        shim(),
        functions(by_name, builds),
        search.build_js(),
        'const BUILD = { ' + ', '.join(s + ': ' + fn_name(b) for s, (b, _, _) in STEPS.items()) + ' };',
        'const PROVIDER = ' + json.dumps(providers) + ';',
        'let data = items[0].json;',
        'let buildItems = items;',
        "if ($prevNode.name === 'ARBW: Article List') {",
        "  const prior = $('LLM: Parse').first(0,-1).json;",
        "  if (!prior || prior.llmStep !== 'P3' || !prior.needsLinkCandidates) throw Error('Unexpected ARBW response');",
        "  const res = data.response;",
        "  const ok = data.status === 200 && res && Array.isArray(res.results) && res.result_count === res.results.length;",
        "  if (!ok && prior.r3External) return [__fail(prior, Error('ARBW article list unavailable'))];",
        "  data = {...prior, needsLinkCandidates:false, arbwListStatus:ok?'ok':'unavailable', arbwArticles:ok?res.results.filter(a=>a.site_id===prior.siteId).map(a=>({site_id:a.site_id,wp_post_id:a.wp_post_id,title:a.title,url:a.url})):[]};",
        '  buildItems = [{json:data}];',
        '}',
        "if (data.llmStep === 'P3' && data.needsLinkCandidates) return [{json:{operation:'article_list'}}];",
        'const step = data.llmStep;',
        "if (!BUILD[step]) throw new Error('SHAMAN_RUN_NG: 工程「' + step + '」がありません');",
        '// 使用量は、この item までの分を、出す item すべてに付ける（Parse がこの回の分を足す）。',
        'const usageRows = data.usageRows || [];',
        'let out;',
        'try {',
        "  if (step === 'P1' && data.siteId === 'site-a.example') return await buildOpenAISearch(data);",
        '  out = await BUILD[step].call(this, __input(buildItems), __ref);',
        '} catch (e) {',
        '  return [__fail(data, e)];',
        '}',
        'const at = Date.now();',
        'return out.map(it => ({ json: Object.assign({}, it.json, {',
        '  llmStep: step, route: PROVIDER[step], apiRequestedAt: at, usageRows: usageRows',
        '}), binary: it.binary }));',
    ])


def usage_row_function():
    """本番の Usage: Row のコードを、工程と Build のノードを引数で受ける関数にする。"""
    js = gw.USAGE_ROW_JS
    head = 'var STEP = __STEP__, STAMP = __STAMP__;\n'
    if js.count(head) != 1:
        raise ValueError('USAGE_ROW_JS の先頭が想定と違います')
    js = js.replace(head, '')
    return 'function usageRowsOf(items, STEP, STAMP) {\n' + js + '\n}\n'


def parse_js(by_name):
    parses = [p for _, p, _ in STEPS.values()]
    others = ['P6: Images Ready', 'Build WP Post', 'WP: Validate Post Target', 'P6: Save Article', 'P6: Upload Abort']
    return '\n'.join([
        shim(),
        functions(by_name, parses + others),
        usage_row_function(),
        search.PARSE_JS,
        *post_lines(),
        *draft_lines(),
        'const PARSE = { ' + ', '.join(s + ': ' + fn_name(p) for s, (_, p, _) in STEPS.items()) + ' };',
        "const built = $('LLM: Build').all(0, -1);",
        'const data = built[0].json;',
        'const step = data.llmStep;',
        "if (step === 'P1' && data.p1OpenAI) return parseOpenAISearch(data, items[0].json);",
        '// この回の API の応答（HTTP ノードの出力）。使用量は、Parse が失敗しても残す。',
        "const rows = (data.usageRows || []).concat(usageRowsOf(items, step, 'LLM: Build').map(r => data.r3External ? Object.assign({}, r.json, { 'キューの行': data.requestId, 'SITE_ID': data.siteId, 'KEYWORD': data.KEYWORD }) : r.json));",
        'function next(list, extra) {',
        '  return list.map(it => ({ json: Object.assign({}, it.json, { usageRows: rows }, extra), binary: it.binary }));',
        '}',
        'try {',
        '  let out = await PARSE[step].call(this, __input(items), __ref);',
        '  const first = out[0].json;',
        "  if (step === 'P1') return next(out, { llmStep: first.p1Retry ? 'P1' : 'P2', route: 'build' });",
        "  if (data.r3External && step === 'P2' && first.p2Retry) throw new Error('R3_P2_QUALITY_GATE: ' + first.p2QualityFeedback);",
        "  if (step === 'P2') return next(out, { llmStep: first.p2Retry ? 'P2' : 'P3', needsLinkCandidates: !first.p2Retry, route: 'build' });",
        gw.LINK_POLICY_JS[gw.LINK_POLICY_JS.index('function articleStats'):].rstrip(),
        "  if (step === 'P3') {",
        "    // Preserve the legacy rewrite path. New articles use the same body statistics as WP posting.",
        "    const articleHtml = first.htmlContent || '';",
        "    const bodyHtml = articleHtml.replace(/<h1[^>]*>[\\s\\S]*?<\\/h1>\\s*/i, '');",
        "    const p3Characters = articleStats(bodyHtml, {internal: 0, external: 0}).characters;",
        "    if (data.processType === 'rewrite' || p3Characters < 5000) return next(out, { llmStep: 'P4', route: 'build', p3Characters });",
        "    return next(out, { llmStep: 'P5', route: 'build', articleHtml, p3Characters, p4QualityIssues: null });",
        "  }",
        "  if (step === 'P4' && data.r3External) {",
        "    if (first.p4Retry || first.p4QualityIssues) throw new Error('R3_P4_QUALITY_GATE: ' + (first.p4QualityFeedback || first.p4QualityIssues));",
        "    return next(out, { llmStep: 'P5', route: 'build' });",
        "  }",
        "  if (step === 'P4') return next(out, { llmStep: first.p4Retry ? 'P4' : 'P5', route: 'build' });",
        "  if (step === 'P5') {",
        "    if (first.IMAGE_TRIGGER === 'TRUE') return next(out, { route: 'refs' });",
        "    return next(await preparePost.call(this, next(out, {})), { route: 'post' });",
        '  }',
        "  if (step === 'P6A') {",
        "    // 節の計画に失敗したら、本番と同じく途中保存して「画像エラー」にする（P6: Plan Error? → P6: Error Gate?）。",
        "    if (first.p6Status) return next(await saveDraft.call(this, next(out, {}), false), {});",
        "    return next(out, { llmStep: 'P6', route: 'build' });",
        '  }',
        "  // P6：作り直す節があれば待ってから作り直す（P6: Retry Images? → P6: Retry Wait）。",
        "  if (first.p6RetryNeeded) return next(out, { llmStep: 'P6', route: 'wait' });",
        "  out = await " + fn_name('P6: Images Ready') + ".call(this, __input(out), __ref);",
        "  // 本番の P6: Error Gate? と同じく item ごとに分ける：p6Status のある item は途中保存へ、ほかはアップロードへ。",
        "  const failed = out.filter(it => it.json.p6Status), ready = out.filter(it => !it.json.p6Status);",
        "  if (failed.length) return next(await saveDraft.call(this, next(failed, {}), false), {});",
        "  return next(ready, { route: 'upload' });",
        '} catch (e) {',
        '  const f = __fail(data, e);',
        '  f.json.usageRows = rows;',
        '  return [f];',
        '}',
    ])


def references_js():
    """参考画像（本番の P6: Find IMG Root 〜 Read Reference Images）。3 回に分けて動く。

    1. Route の refs から：フォルダー ID が設定に無ければ、一覧もダウンロードも通らずに P6A へ。
    2. P6: List Reference Images から：フォルダーそのものが一覧に無ければ止める（共有の外れ・ID の誤り）。
       画像が 0 枚なら、ダウンロードを通らずに P6A へ。あれば 1 枚ずつダウンロードへ。
    3. P6: Download Reference Images から：1 枚でも失敗していたら止める（本番と同じ）。

    記事のデータは item で持ち回る（1 の出力 → list、2 の出力 → download の各 item）。2・3 では、直前に通った
    Route の実行の、その経路の出力（list・download）だけを読む。Route はこのノードに来るたびに動くので、
    最初の refs の出力を後から読むことはしない（n8n の runIndex -1 はノードの最後の実行を指す）。
    """
    mimes = json.dumps(list(gw.REFERENCE_MIMES))
    return '\n'.join([
        'const MIMES = ' + mimes + ';',
        "const FILE_KEYS = ['id', 'name', 'mimeType', 'route'];",
        'function articleOf(json) { const d = Object.assign({}, json); FILE_KEYS.forEach(k => delete d[k]); return d; }',
        'const from = $prevNode.name;',
        "const via = from === 'P6: List Reference Images' ? $('Route').all(" + str(ROUTE_INDEX['list']) + ", -1)"
        "  : from === 'P6: Download Reference Images' ? $('Route').all(" + str(ROUTE_INDEX['download']) + ', -1) : items;',
        "if (!via.length) throw new Error('SHAMAN_RUN_NG: P6: References に記事のデータが届いていません（' + from + ' から）');",
        'const data = articleOf(via[0].json);',
        'const FOLDER_MIME = ' + json.dumps(gw.DRIVE_FOLDER_MIME) + ';',
        'function toP6A(referenceImages, note) {',
        "  return [{ json: Object.assign({}, data, { referenceImages: referenceImages, imageReferenceNote: note, llmStep: 'P6A', route: 'build' }) }];",
        '}',
        'function fail(msg) {',
        "  return [{ json: Object.assign({}, data, { route: 'fail', fatalError: msg }) }];",
        '}',
        "if (from === 'Route') {",
        "  if (!data.imgFolderId) return toP6A([], '参照画像なし（フォルダ無し）');",
        "  return [{ json: Object.assign({}, data, { route: 'list' }) }];",
        '}',
        "if (from === 'P6: List Reference Images') {",
        '  const error = items.find(it => it.json && it.json.error);',
        "  if (error) return fail('参考画像の一覧を取れません: ' + String(error.json.error.message || error.json.error).substring(0, 300));",
        '  const listed = items.map(it => it.json || {});',
        '  if (!listed.some(f => f.id === data.imgFolderId && f.mimeType === FOLDER_MIME)) {',
        "    return fail('SHAMAN_DRIVE_IMG_ACCESS_LOST: 参考画像のフォルダー（' + data.imgFolder + '）が見えません。共有と config/image_folders.json の ID を確認してください');",
        '  }',
        '  const files = listed.filter(f => f.id && MIMES.indexOf(f.mimeType) >= 0);',
        "  if (files.length === 0) return toP6A([], '参照画像なし（0枚）');",
        "  return files.map(f => ({ json: Object.assign({}, data, { id: f.id, name: f.name, mimeType: f.mimeType, route: 'download' }) }));",
        '}',
        '// ダウンロードに渡した item（記事のデータ＋ファイル）。順番はダウンロードの結果と同じ。',
        'const listed = via.map(it => it.json);',
        'const referenceImages = [];',
        'for (let i = 0; i < items.length; i++) {',
        '  const bin = items[i].binary && items[i].binary.data;',
        '  const err = items[i].json && items[i].json.error;',
        '  if (err || !bin || MIMES.indexOf(bin.mimeType) < 0) {',
        "    return fail('参考画像のダウンロードに失敗: ' + ((listed[i] && listed[i].name) || ('画像 ' + (i + 1))) + (err ? ' / ' + String(err.message || err).substring(0, 300) : ''));",
        '  }',
        "  const buf = await this.helpers.getBinaryDataBuffer(i, 'data');",
        "  referenceImages.push({ b64: buf.toString('base64'), mime: bin.mimeType, file: bin.fileName || ('ref-' + (i + 1)) });",
        '}',
        "if (referenceImages.length !== listed.length) return fail('参考画像のダウンロード結果が ' + referenceImages.length + ' 枚です（一覧は ' + listed.length + ' 枚）');",
        'const totalBytes = referenceImages.reduce((n, r) => n + Math.floor(r.b64.length * 3 / 4), 0);',
        'if (totalBytes > ' + str(gw.MAX_REFERENCE_BYTES) + ') {',
        "  return fail('参考画像の合計が ' + Math.round(totalBytes / 1048576) + 'MB です（上限 "
        + str(gw.MAX_REFERENCE_BYTES // 1048576) + "MB）。フォルダー「' + data.imgFolder + '」の画像を減らすか小さくしてください');",
        '}',
        'referenceImages.sort((a, b) => a.file < b.file ? -1 : (a.file > b.file ? 1 : 0));',
        "return toP6A(referenceImages, '');",
    ])


def collect_js(by_name):
    """アップロードの結果をまとめ、画像を本文に入れて投稿を準備する。失敗があれば途中保存して止める。"""
    return '\n'.join([
        shim(),
        functions(by_name, ['WP: Collect Uploads', 'Build Updated HTML', 'Build WP Post', 'WP: Validate Post Target',
                            'P6: Save Article', 'P6: Upload Abort']),
        *post_lines(),
        *draft_lines(),
        "const base = $('LLM: Parse').first(0, -1).json;",
        'try {',
        '  const results = ' + call('WP: Collect Uploads', 'items') + ';',
        '  const keep = { usageRows: base.usageRows };',
        '  const withRows = results.map(it => ({ json: Object.assign({}, it.json, keep) }));',
        "  if (results[0].json.batchUploadError) return await saveDraft.call(this, withRows, true);",
        '  const html = ' + call('Build Updated HTML', 'withRows') + ';',
        '  const post = await preparePost.call(this, html);',
        "  return post.map(it => ({ json: Object.assign({}, it.json, keep, { route: 'post' }) }));",
        '} catch (e) {',
        '  return [__fail(base, e)];',
        '}',
    ])


def draft_load_js(by_name):
    """途中保存を読む（本番の Load Saved Article）。使えなければ「エラー」で終える（Draft Unusable）。"""
    return '\n'.join([
        shim(),
        functions(by_name, ['Load Saved Article', 'Draft Unusable']),
        'let out;',
        'try {',
        '  if (items[0] && items[0].json && items[0].json.error) throw new Error(String(items[0].json.error.message || items[0].json.error));',
        '  out = ' + call('Load Saved Article', 'items') + ';',
        "  return out.map(it => ({ json: Object.assign({}, it.json, { route: 'refs' }) }));",
        '} catch (e) {',
        "  out = " + call('Draft Unusable', "[{ json: { error: { message: String((e && e.message) || e) } } }]") + ';',
        "  return out.map(it => ({ json: Object.assign({}, it.json, { route: 'finish' }) }));",
        '}',
    ])


def draft_references_js(by_name):
    """Resume path: Draft: Load -> Route(refs) -> P6: References.
    Share a physical Code node, keeping the two original bodies and Route outputs unchanged.
    """
    return '\n'.join([
        'if ($prevNode.name === "Draft From File") {',
        '// BEGIN original Draft: Load',
        gw.ITEMS_PRELUDE + draft_load_js(by_name),
        '// END original Draft: Load',
        '}',
        '{',
        '// BEGIN original P6: References',
        gw.ITEMS_PRELUDE + references_js(),
        '// END original P6: References',
        '}',
    ])


def draft_saved_js():
    """保存の結果（本番の P6: Draft Saved / Draft Save Failed / Abort Draft Saved / Abort Draft Failed）。"""
    return '\n'.join([
        "const data = Object.assign({}, $('Route').first(" + str(ROUTE_INDEX['saveDraft']) + ', -1).json);',
        'delete data.draftJson;',
        'const err = items.find(it => it.json && it.json.error);',
        "const reason = err ? String(err.json.error.message || err.json.error).substring(0, 300) : '';",
        'if (data.draftAbort) {',
        "  const msg = data.abortMessage + (err ? '（途中保存にも失敗: ' + reason + '）' : '（途中保存: ' + data.draftFile + '）');",
        "  return [{ json: Object.assign(data, { route: 'fail', fatalError: msg }) }];",
        '}',
        'if (err) {',
        "  return [{ json: Object.assign(data, { route: 'finish', p6Status: 'draft_save_error', wpPostId: null, wpPostLink: null,",
        "    wpError: '画像の生成に失敗し（' + (data.p6Status || '不明') + '）、途中保存にも失敗しました: ' + reason }) }];",
        '}',
        "return [{ json: Object.assign(data, { route: 'finish', p6Status: 'image_error', articleDraftFile: data.draftFile,",
        '  wpPostId: null, wpPostLink: null }) }];',
    ])


def finish_js(by_name):
    """記事の終わり：投稿の応答を読み（Parse WP Response）、キューに書く値を作る（Cleanup）。"""
    return '\n'.join([
        shim(),
        functions(by_name, ['Parse WP Response', 'Cleanup']),
        "// R3: the same authenticated HTTP node reads the original (GET) and creates a separate draft (POST).",
        "// Never update the original. The most recent Route run is the input for this HTTP response.",
        "if (items[0] && items[0].json && items[0].json.route === 'finish') {",
        "  if (items[0].json.r3External) return [__fail(items[0].json, 'R3_UNEXPECTED_FINISH')];",
        "} else {",
        "  const d = $('Route').first(9, -1).json;",
        "  const res = (items[0] && items[0].json) || {};",
        "  if (d.r3External) {",
        "    if (d.r3Lookup === true) {",
        "      if (items.length !== 1 || res.error || res.id !== d.targetWpPostId || res.type !== 'post' || res.status !== 'publish'",
        "          || !Number.isSafeInteger(res.featured_media) || res.featured_media < 0",
        "          || !Array.isArray(res.categories) || !res.categories.every(id => Number.isSafeInteger(id) && id > 0)) {",
        "        return [__fail(d, 'R3_ORIGINAL_POST_INVALID: ' + String(res.code || (res.error && (res.error.message || res.error)) || 'not a published post with valid metadata').slice(0, 300))];",
        "      }",
        "      const body = JSON.parse(d.wpPostBody);",
        "      body.title = '【リライト】元記事ID ' + d.targetWpPostId + ' ' + body.title;",
        "      body.status = 'draft';",
        "      body.featured_media = res.featured_media;",
        "      body.categories = res.categories;",
        "      return [{ json: Object.assign({}, d, { r3Lookup: false, wpPostBody: JSON.stringify(body), route: 'post' }) }];",
        "    }",
        "    const validId = items.length === 1 && !res.error && Number.isSafeInteger(res.id) && res.id > 0",
        "        && res.id !== d.targetWpPostId && res.type === 'post' && res.status === 'draft';",
        "    const link = validId && typeof res.link === 'string' && res.link.startsWith(d.wpUrl + '/') ? res.link : null;",
        "    const result = Object.assign({}, d, { r3PostAttempted: true, wpPostId: validId ? res.id : null, wpPostLink: link });",
        "    delete result.wpPostBody;",
        "    if (!validId || !link) return [__fail(result, 'R3_DRAFT_POST_UNCONFIRMED: ' + String(res.code || (res.error && (res.error.message || res.error)) || 'invalid draft response').slice(0, 300))];",
        "    return [{ json: Object.assign(result, { route: 'externalDone' }) }];",
        "  }",
        "  // Normal production transport failures still fail the execution, as before.",
        "  if (res.error) throw new Error(String(res.error.message || res.error));",
        "}",
        'let data = items;',
        "if (!(items[0] && items[0].json && items[0].json.route === 'finish')) {",
        '  data = ' + call('Parse WP Response', 'items') + ';',
        "  data = data.map(it => ({ json: Object.assign({}, it.json, { usageRows: $('Route').first("
        + str(ROUTE_INDEX['post']) + ', -1).json.usageRows }) }));',
        '}',
        'const out = ' + call('Cleanup', 'data') + ';',
        '// Queue: Update が読む values と、行を探す claimKey（確保のときに書いた開始日時）。',
        "const claimKey = $('Map Variables').first(0, -1).json.pipelineStartedAt;",
        "return out.map(it => ({ json: Object.assign({}, it.json, { values: it.json.queueValues, claimKey: claimKey, route: 'queueWrite' }) }));",
    ])


def usage_rows_js():
    """記事の終わりに、ためた使用量を 1 回で書く行にする。キューの書き戻しの確認もここでする。"""
    check = gw.code_body(gw.sheetsUpdateCheckNode('x', 'Queue: Update', [0, 0],
                                                   suffix_js="' / WP 投稿 ID: ' + (done.wpPostId || 'なし')"
                                                             " + '（STATUS は「処理中」のまま。WordPress を確かめてから手で直す）'")
                         ['parameters']['jsCode'])
    return '\n'.join([
        'let data, fatal = null;',
        "// Route から来たら失敗（fail、または行き先に無い値の fallback）。Queue: Update から来たら記事の終わり。",
        "if ($prevNode.name === 'Route') {",
        '  data = (items[0] && items[0].json) || {};',
        "  fatal = data.route === 'externalDone' && data.r3External ? null : data.route === 'fail' ? data.fatalError",
        "    : 'SHAMAN_RUN_NG: Route に行き先「' + String(data.route) + '」がありません';",
        '} else {',
        "  const done = $('Article: Finish').first(0, -1).json;",
        '  data = done;',
        '  try {',
        '    await (async () => {',
        check,
        '    })();',
        '  } catch (e) { fatal = String((e && e.message) || e); }',
        '}',
        "let mv = {}; try { mv = $('Map Variables').first(0, -1).json || {}; } catch (e) {}",
        'const rows = (data.usageRows || []).slice();',
        'if (rows.length === 0) {',
        "  rows.push({ '日時': new Date().toISOString(), '実行ID': String($execution.id), 'キューの行': data.r3External ? data.requestId : mv.rowIndex,",
        "    'SITE_ID': data.r3External ? data.siteId : (mv.siteId || ''), 'KEYWORD': data.r3External ? data.KEYWORD : (mv.KEYWORD || ''), '工程': '（API の呼び出しなし）' });",
        '}',
        'const summary = Object.assign({}, data);',
        'delete summary.usageRows; delete summary.queueValues; delete summary.values;',
        '// 記録のあと、Run: End が _end を見て、成功なら通知へ、失敗なら実行を止める。',
        'return rows.map((r, i) => ({ json: Object.assign({}, r, i === 0 ? { _end: { fatalError: fatal, summary: summary } } : {}) }));',
    ])


RUN_END_JS = '\n'.join([
    "const end = $('Usage: Rows').first(0, -1).json._end;",
    "const sent = $('Usage: Rows').all(0, -1).length;",
    '// Usage: Write の結果を確かめる（失敗しても止めずに出力する設定なので、ここで見る）。',
    'const failed = items.filter(it => it.json && it.json.error);',
    'const written = items.filter(it => it.json && !it.json.error && Object.keys(it.json).length > 0);',
    'let usageError = null;',
    'if (failed.length) {',
    '  const e = failed[0].json.error;',
    "  usageError = 'API使用量を書けません: ' + String((e && e.message) || e).substring(0, 300);",
    '} else if (written.length !== sent) {',
    "  usageError = 'API使用量の書き込みが ' + written.length + ' 行です（' + sent + ' 行のはず）';",
    '}',
    "if (end.summary && end.summary.r3External) {",
    "  const d = end.summary;",
    "  const error = [end.fatalError, usageError].filter(Boolean).join(' / ');",
    "  const draftPostId = Number.isSafeInteger(d.wpPostId) && d.wpPostId > 0 ? d.wpPostId : null;",
    "  const draftLink = draftPostId && typeof d.wpPostLink === 'string' ? d.wpPostLink : null;",
    "  const ok = !error && !!draftPostId && !!draftLink;",
    "  return [{ json: { route: 'externalResult', requestId: d.requestId, executionId: String($execution.id),",
    "    ok, stage: ok ? 'drafted' : (d.r3PostAttempted || d.r3Lookup ? 'post' : 'generation'), draftPostId, draftLink,",
    "    quality: draftPostId ? { p4QualityIssues: d.p4QualityIssues || null, articleStats: d.articleStats || null, arbwListStatus: d.arbwListStatus || null } : null,",
    "    error: ok ? null : (error || 'R3_DRAFT_POST_UNCONFIRMED').slice(0, 2000) } }];",
    "}",
    "const wpId = (end.summary && end.summary.wpPostId) || 'なし';",
    'if (end.fatalError) {',
    "  throw new Error((String(end.fatalError) + (usageError ? ' / ' + usageError : '') + ' / WP 投稿 ID: ' + wpId).substring(0, 2000));",
    '}',
    '// 記事は終わっている。止めずに、成功の通知に警告として出す（実行データにも使用量の行が残る）。',
    "if (usageError) usageError += '（WP 投稿 ID: ' + wpId + '。行は実行 ' + $execution.id + ' の Usage: Rows の出力にある）';",
    "return [{ json: Object.assign({}, end.summary, { usageError: usageError, route: 'notify' }) }];",
])


def prepare_media_js(by_name):
    """本番の WP: Validate Upload Target と WP: Prepare Media。送り先が SITE_ID のサイトかを、上げる直前に確かめる
    （途中保存から再開した記事も、保存した値で確かめる）。"""
    return '\n'.join([
        shim(),
        functions(by_name, ['WP: Validate Upload Target', 'WP: Prepare Media']),
        'const checked = ' + call('WP: Validate Upload Target', 'items') + ';',
        'return ' + call('WP: Prepare Media', 'checked') + ';',
    ])


def queue_start_js():
    check = gw.code_body(gw.sheetsUpdateCheckNode('x', 'Queue: Claim', [0, 0])['parameters']['jsCode'])
    return '\n'.join([
        'await (async () => {',
        check,
        '})();',
        "const mv = $('Map Variables').first(0, -1).json;",
        '// 「画像エラー」の行は、途中保存から画像だけを作り直す（本番の Check Article Status）。',
        "if (mv.STATUS === '画像エラー') return [{ json: Object.assign({}, mv, { route: 'readDraft' }) }];",
        "return [{ json: Object.assign({}, mv, { llmStep: 'P1', route: 'build', usageRows: [] }) }];",
    ])


EXTERNAL_PICK_JS = r"""async function externalPick(registryItems) {
  const requests = $('R3: Input').all(0, -1);
  const req = requests.length === 1 ? (requests[0].json || {}) : {};
  const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  const requestId = typeof req.requestId === 'string' && uuid.test(req.requestId) ? req.requestId : null;
  function reject(reason) {
    return [{ json: { route: 'externalResult', requestId, executionId: String($execution.id), ok: false,
      stage: 'input', draftPostId: null, draftLink: null, quality: null, error: reason } }];
  }
  if (requests.length !== 1 || !requestId) return reject('R3_INVALID_REQUEST_ID');
  const required = ['siteId', 'processType', 'keyword', 'option1', 'knowledge'];
  if (required.some(k => typeof req[k] !== 'string' || !req[k].trim())) return reject('R3_REQUIRED_FIELD');
  const siteId = req.siteId.trim().toLowerCase();
  const isDomain = /^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(siteId);
  if (registryItems.some(it => it.json && it.json.error)) return reject('R3_REGISTRY_READ_FAILED');
  const registry = new Set(registryItems.map(it => String((it.json || {}).SITE_ID || '').trim().toLowerCase()).filter(Boolean));
  if (!isDomain || !registry.has(siteId)) return reject('R3_SITE_NOT_REGISTERED');
  if (!['new', 'rewrite'].includes(req.processType)) return reject('R3_INVALID_PROCESS_TYPE');
  const rewrite = req.processType === 'rewrite';
  if (rewrite ? !Number.isSafeInteger(req.targetWpPostId) || req.targetWpPostId <= 0
              : req.targetWpPostId !== undefined && req.targetWpPostId !== null) return reject('R3_INVALID_TARGET');
  if (rewrite && (typeof req.rewritePlan !== 'string' || !req.rewritePlan.trim())) return reject('R3_PLAN_REQUIRED');
  if (!rewrite && req.rewritePlan !== undefined && req.rewritePlan !== null) return reject('R3_UNEXPECTED_PLAN');
  for (const k of ['author', 'firstPerson']) {
    if (req[k] !== undefined && (typeof req[k] !== 'string' || !req[k].trim())) return reject('R3_INVALID_OPTION');
  }
  if (req.imageTrigger !== undefined && typeof req.imageTrigger !== 'boolean'
      && req.imageTrigger !== 'TRUE' && req.imageTrigger !== 'FALSE') return reject('R3_INVALID_IMAGE_TRIGGER');
  if (rewrite && req.imageTrigger !== true && req.imageTrigger !== 'TRUE') return reject('R3_IMAGE_REQUIRED');
  const requiredHeadings = ['メインキーワードと検索意図', '関連キーワード', '記事に使える具体的な事実',
    '数値・製品仕様・固有名詞', '確認できなかった情報', '情報源'];
  const headings = req.knowledge.split(/\r?\n/).filter(l => /^## /.test(l)).map(l => l.slice(3).trim());
  if (requiredHeadings.some(h => headings.filter(x => x === h).length !== 1)
      || requiredHeadings.some((h, i) => i && headings.indexOf(h) <= headings.indexOf(requiredHeadings[i - 1])))
    return reject('R3_INVALID_KNOWLEDGE_HEADINGS');
  const SITES = __SITES__;
  const overrides = Object.prototype.hasOwnProperty.call(SITES, siteId) ? SITES[siteId] : {};
  const row = { siteId, siteConfig: Object.assign({}, overrides, { WP_URL: 'https://' + siteId }), rowIndex: null,
    'KEYWORD\n（必須）\nフォーカスキーワード': req.keyword.trim(),
    'OPTION1\n（必須）\n記事の結論・スタンス': req.option1,
    'AUTHOR\n（省略可）\n執筆者名': req.author,
    'FIRSTPERSON\n（省略可）\n一人称': req.firstPerson,
    'IMAGE_TRIGGER\n（省略可）\nTRUE/FALSE': req.imageTrigger === true || req.imageTrigger === 'TRUE' ? 'TRUE' : 'FALSE' };
  const mv = (await f_Map_Variables.call(this, __input([{ json: row }]), __ref))[0].json;
  return [{ json: Object.assign({}, mv, { r3External: true, requestId, processType: req.processType,
    targetWpPostId: rewrite ? req.targetWpPostId : null, rewritePlan: rewrite ? req.rewritePlan : '',
    p1Knowledge: req.knowledge, p1ResearchStatus: '外部ナレッジ（RCAO）',
    llmStep: 'P2', route: 'build', usageRows: [] }) }];
}"""


def map_variables_body(by_name, folders):
    body = gw.code_body(by_name['Map Variables']['parameters']['jsCode'])
    anchor = "  imgFolder: String(sc.IMG_FOLDER || item.siteId || ''),"
    if body.count(anchor) != 1:
        raise ValueError('Map Variables の imgFolder の行が見つかりません')
    return body.replace(anchor, anchor + '\n  imgFolderId: (' + json.dumps(folders, ensure_ascii=False)
                        + ")[String(item.siteId || '')] || '',", 1)


def pick_js(by_name, folders):
    """本番の Queue: Parse と Filter Rows。記事ごとにキューを読み直し、1 行だけを選ぶ（選んだらすぐ確保する）。

    この実行で扱った行（実行ID がこの実行のもの）は選ばない。予定の実行は 1 記事で終える（本番と同じ）。
    """
    return '\n'.join([
        shim(),
        functions(by_name, ['Queue: Parse', 'Filter Rows']),
        'async function f_Map_Variables($input, $) {\n' + map_variables_body(by_name, folders) + '\n}\n',
        EXTERNAL_PICK_JS.replace('__SITES__', gw.js_str(gw.load_sites())),
        "if ($('R3: Input').isExecuted === true) return await externalPick.call(this, items);",
        "if (items.some(it => it.json && it.json.error)) throw new Error('WP_SITE_REGISTRY_READ_FAILED');",
        'const RUN_COL = ' + json.dumps(RUN_ID_COL, ensure_ascii=False) + ';',
        '// 実行の結果（本番の Run Result と同じ形。Actions「SHAMAN | n8n Workflow実行」が Webhook の応答で読む）。',
        'function runResult() {',
        "  const items = $('Queue: Read').all(0, -1);",
        run_result_body(),
        '}',
        "const NO_WORK = [{ json: Object.assign({ shamanScheduledNoWork: true, route: 'queue' }, runResult()[0].json) }];",
        "const handled = $('Discord: Notify Success').isExecuted === true;",
        "const one = $('Webhook').isExecuted ? ($('Webhook').first().json.body || {}).productionOne : null;",
        "if (one != null && (typeof one !== 'object' || one.siteId !== 'site-a.example' || typeof one.keyword !== 'string' || !one.keyword.trim())) throw new Error('SHAMAN_RUN_NG: invalid productionOne');",
        "if (handled && one) return NO_WORK;",
        "if (handled && $('Daily Schedule').isExecuted === true) return NO_WORK;",
        'let parsed = ' + call('Queue: Parse', 'items') + ';',
        'if (parsed.length === 1 && parsed[0].json.shamanScheduledNoWork) return NO_WORK;',
        "parsed = parsed.filter(it => String(it.json[RUN_COL] || '') !== String($execution.id));",
        'let passed;',
        'try {',
        '  passed = ' + call('Filter Rows', 'parsed') + ';',
        '} catch (e) {',
        '  // 1 記事以上終えたあとで残りが無いのは、正常な終わり。最初から 0 件なら本番と同じく止める。',
        "  if (handled && String(e.message).indexOf('処理対象が0件') >= 0) return NO_WORK;",
        '  throw e;',
        '}',
        "if (one) {",
        "  passed = passed.filter(it => it.json.siteId === one.siteId && String(it.json['KEYWORD\\n（必須）\\nフォーカスキーワード'] || '').trim() === one.keyword && it.json['STATUS\\n【自動】'] === '待機中' && !it.json['WP_POST_ID\\n【自動】']);",
        "  if (passed.length !== 1) throw new Error('SHAMAN_RUN_NG: productionOne must identify exactly one new waiting article');",
        "}",
        "return passed.slice(0, 1).map(it => ({ json: Object.assign({}, it.json, { route: 'queue' }) }));",
    ])


def run_result_body():
    """本番の RUN_RESULT_JS。キューを読み直した最新の行で、この実行が確保した行を見る。"""
    return gw.RUN_RESULT_JS


def map_variables_js(by_name, folders):
    """本番の Map Variables と Queue: Check Claim。選んだ行を、確保の直前に読み直した行（Queue: Recheck）と照合する。

    SITE_ID・KEYWORD が読んだときと同じで、STATUS がまだ確保できる（待機中・画像エラー、再開ならその行）ときだけ
    確保へ進む。違えば本番と同じく止める（別の実行が確保した・人が変えた・行が動いた）。
    """
    body = map_variables_body(by_name, folders)
    return '\n'.join([
        shim(),
        'async function f_Map_Variables($input, $) {\n' + body + '\n}\n',
        functions(by_name, ['Queue: Check Claim']),
        "const picked = $('Queue: Pick').all(0, -1);",
        'const mv = (' + call('Map Variables', 'picked') + ')[0].json;',
        '// 本番の Check Claim は、選んだ行を $(\'Map Variables\') で読む。ここでは今作った mv を渡す。',
        "const refs = (name) => name === 'Map Variables' ? { first: () => ({ json: mv }) } : $(name);",
        'await ' + fn_name('Queue: Check Claim') + '.call(this, __input(items), refs);',
        '// 本番の照合は「今も確保できる STATUS か」だけを見る。ここでは選んだときの STATUS と完全に同じかも見る',
        '// （待機中 ⇄ 画像エラー の変化を通すと、古い STATUS で P1 からか途中保存からかを選んでしまう）。',
        'const STATUS_COL = ' + json.dumps('STATUS\n【自動】', ensure_ascii=False) + ';',
        'const fresh = items.map(it => it.json || {}).find(r => Number(r.row_number) === Number(mv.rowIndex)) || {};',
        "if (String(fresh[STATUS_COL] || '') !== String(mv.STATUS || '')) {",
        "  throw new Error('キューの行 ' + mv.rowIndex + ' の STATUS が、選んだとき（' + mv.STATUS + '）から「' + String(fresh[STATUS_COL] || '') + '」に変わりました（確保しない）');",
        '}',
        'return [{ json: mv }];',
    ])


def lean_code(name, js, pos):
    """Code ノード。取り込んだ関数の中の items と別に、外側でも items を $input.all() で明示して受け取る。"""
    if gw._ITEMS_USED.search(js) and not js.startswith(gw.ITEMS_PRELUDE):
        js = gw.ITEMS_PRELUDE + js
    return gw.code(name, js, pos)


def route_node(pos):
    rules = [{'conditions': {
        'options': {'caseSensitive': True, 'leftValue': '', 'typeValidation': 'strict', 'version': 2},
        'conditions': [{'id': 'route-' + r, 'leftValue': "={{ $json.operation === 'article_list' ? 'arbw' : $json.route }}", 'rightValue': r,
                        'operator': {'type': 'string', 'operation': 'equals'}}],
        'combinator': 'and'}, 'renameOutput': True, 'outputKey': r} for r, _ in ROUTES]
    return {'parameters': {'rules': {'values': rules}, 'options': {'fallbackOutput': 'extra'}},
            'id': gw.uid(), 'name': 'Route', 'type': 'n8n-nodes-base.switch', 'typeVersion': 3.2, 'position': pos}


def renamed(by_name, old, new, pos, **changes):
    node = copy.deepcopy(by_name[old])
    node.update({'name': new, 'id': gw.uid(), 'position': pos}, **changes)
    return node


def buildLeanWorkflow():
    prod, by_name = prod_nodes()
    folders = load_image_folders()
    code = lean_code
    nodes = []

    def add(node):
        nodes.append(node)
        return node

    add({'id': gw.uid(), 'name': 'ARBW: Article List', 'type': 'n8n-nodes-base.executeWorkflow',
         'typeVersion': 1.2, 'position': [2400, -480], 'onError': 'continueRegularOutput',
         'parameters': {'source': 'database', 'workflowId': {'__rl': True, 'mode': 'id', 'value': 'LRNQViszIVlqHhWR'},
                        'mode': 'once', 'options': {'waitForSubWorkflow': True}}})
    add(gw.sticky('WF README', '\n'.join([
        '## SHAMAN',
        '本番。前の本番を 40 ノード以内に組み直したもの（generate_workflows_lean.py、DOCS/SHAMAN_LEAN.md）。',
        '各工程のコードは前の本番と同じ。組み方だけが違う。',
        '',
        'LLM: Build → HTTP → LLM: Parse を工程ごとに回す。分岐は Route に集める。',
        'API使用量は記事の終わりに 1 回で書く。',
    ]), [-20, -320], 7, 640, 220))
    webhook = add(gw.runWebhookNode(WEBHOOK_PATH, [0, 300], name='Webhook'))
    add(renamed(by_name, 'Daily Schedule', 'Daily Schedule', [0, 500]))
    add(renamed(by_name, 'Queue: Read', 'Queue: Read', [200, 400]))
    registry = add(renamed(by_name, 'Sites: Read Registry', 'Sites: Read Registry', [400, 400]))
    registry['onError'] = 'continueRegularOutput'
    add(code('Queue: Pick', pick_js(by_name, folders), [600, 400]))
    idle = add(renamed(by_name, 'Daily: Idle?', 'Daily: Idle?', [800, 400]))
    idle['parameters']['conditions']['conditions'][0]['leftValue'] = "={{ $json.shamanScheduledNoWork === true || $json.route === 'externalResult' }}"
    # 確保の直前に読み直す（本番の Queue: Recheck）。照合は Map Variables が行う。
    add(renamed(by_name, 'Queue: Recheck', 'Queue: Recheck', [1000, 400]))
    add(code('Map Variables', map_variables_js(by_name, folders), [1200, 400]))
    claim = add(renamed(by_name, 'Queue: Claim', 'Queue: Claim', [1400, 400]))
    claim['parameters']['columns']['value'].update({
        'row_number': '={{ $json.rowIndex }}',
        RUN_ID_COL: '={{ $execution.id }}',
        CLAIM_KEY_COL: '={{ $json.pipelineStartedAt }}',
    })
    add(code('Queue: Start', queue_start_js(), [1600, 400]))
    add(route_node([1800, 400]))

    add(code('LLM: Build', build_js(by_name), [2100, 0]))
    for provider, src, timeout in (('gemini', 'Gemini: Research', 1800000),
                                   ('openai', 'Gemini: Generate Content', 600000),
                                   ('image', 'P6: Generate Image', 180000)):
        http = add(renamed(by_name, src, HTTP_NODES[provider], [2400, {'gemini': -200, 'openai': 0, 'image': 200}[provider]]))
        http['parameters']['options']['timeout'] = timeout
        # 失敗も応答として LLM: Parse に渡す。Parse が理由を記録して、使用量を書いてから実行を止める。
        http['onError'] = 'continueRegularOutput'
    add(code('LLM: Parse', parse_js(by_name), [2700, 0]))
    wait = add(renamed(by_name, 'P6: Retry Wait', 'LLM: Wait', [2400, 400]))
    wait['webhookId'] = 'shaman-lean-p6-retry-wait'

    lst = add(renamed(by_name, 'P6: List Reference Images', 'P6: List Reference Images', [2100, 600]))
    # フォルダーそのもの（共有ルートの下にあるか）と、その中の画像を 1 回で取る。フォルダーが無ければ、見えない・ID が違う。
    mimes = ' or '.join("mimeType = '" + m + "'" for m in gw.REFERENCE_MIMES)
    lst['parameters']['queryString'] = ("=(('" + gw.IMG_FOLDER + "' in parents and name = '{{ $json.imgFolder }}' and mimeType = '"
                                        + gw.DRIVE_FOLDER_MIME + "') or ('{{ $json.imgFolderId }}' in parents and ("
                                        + mimes + "))) and trashed = false")
    lst['parameters']['limit'] = gw.MAX_REFERENCE_IMAGES + 1
    lst['onError'] = 'continueRegularOutput'
    dl = add(renamed(by_name, 'P6: Download Reference Image', 'P6: Download Reference Images', [2300, 600]))
    dl['onError'] = 'continueRegularOutput'
    add(code('P6: References', draft_references_js(by_name), [2500, 600]))

    add(code('WP: Prepare Media', prepare_media_js(by_name), [2100, 800]))
    add(renamed(by_name, 'WP: Upload Media', 'WP: Upload Media', [2300, 800]))
    add(code('WP: Collect', collect_js(by_name), [2500, 800]))
    post = add(renamed(by_name, 'WP: Create Post', 'WP: Create Post', [2100, 1000], onError='continueRegularOutput'))
    post['parameters'].update({
        "method": "={{ $json.r3Lookup === true ? \"GET\" : \"POST\" }}",
        "url": "={{ $json.wpUrl.replace(/\\/$/, '') + \"/wp-json/wp/v2/posts\" + ($json.r3Lookup === true ? \"/\" + $json.targetWpPostId : \"\") }}",
        # n8n 2.35.7 reuses the first sendBody setting in GET -> POST loops.
        # Keep body transport enabled; original lookup carries only an empty object.
        "sendBody": True,
        "jsonBody": "={{ $json.r3Lookup === true ? '{}' : $json.wpPostBody }}",
    })
    post['alwaysOutputData'] = True
    add(code('Article: Finish', finish_js(by_name), [2400, 1000]))
    update = add(renamed(by_name, 'Queue: Update', 'Queue: Update', [2600, 1000]))
    # 行番号ではなく、確保のときに書いた開始日時で行を探す。行が動いても同じ行に書き、別の実行が確保し直した行
    # （開始日時が変わる）には書かない。見つからなければ 0 件になり、Usage: Rows が止める。
    cols = update['parameters']['columns']
    cols['value'] = {k: v for k, v in cols['value'].items() if k != 'row_number'}
    cols['value'][CLAIM_KEY_COL] = '={{ $json.claimKey }}'
    cols['matchingColumns'] = [CLAIM_KEY_COL]
    cols['schema'] = [c for c in cols['schema'] if c['id'] != 'row_number']
    add(code('Usage: Rows', usage_rows_js(), [2800, 1000]))
    write = add(renamed(by_name, 'Usage: Write P1', 'Usage: Write', [3000, 1000]))
    write['alwaysOutputData'] = True
    add(code('Run: End', RUN_END_JS, [3200, 1000]))
    success = add(renamed(by_name, 'Discord: Notify Success', 'Discord: Notify Success', [3400, 1000]))
    tail = ' + (r ? "\\n⚠️ " + r : ""); })'
    content = success['parameters']['content']
    if content.count(tail) != 1:
        raise ValueError('Discord: Notify Success の文の終わりが想定と違います')
    success['parameters']['content'] = content.replace(
        tail, ' + (r ? "\\n⚠️ " + r : "") + ($json.usageError ? "\\n⚠️ " + $json.usageError : ""); })', 1)

    read = add(renamed(by_name, 'Read Draft', 'Read Draft', [2100, 1200], onError='continueRegularOutput'))
    add(renamed(by_name, 'Draft From File', 'Draft From File', [2300, 1200], onError='continueRegularOutput'))
    to_file = add(renamed(by_name, 'P6: Draft To File', 'Draft: To File', [2100, 1400], onError='continueRegularOutput'))
    draft_write = add(renamed(by_name, 'P6: Write Draft', 'Draft: Write', [2300, 1400], onError='continueRegularOutput'))
    # 保存先は Route が Draft: To File に渡した item から読む（Convert to File の出力に頼らない）。
    draft_write['parameters']['fileName'] = "={{ $('Route').first(" + str(ROUTE_INDEX['saveDraft']) + ", -1).json.draftFile }}"
    add(code('Draft: Saved', draft_saved_js(), [2500, 1400]))

    add(renamed(by_name, 'Error Trigger', 'Error Trigger', [0, 800]))
    add(renamed(by_name, 'Discord: Notify Error', 'Discord: Notify Error', [200, 800]))

    # S02: internal-only entry; keep existing node IDs and the 40-node limit.
    add({'parameters': {'inputSource': 'passthrough'},
         'id': '00000300-0000-4000-a000-000000000300', 'name': 'R3: Input',
         'type': 'n8n-nodes-base.executeWorkflowTrigger', 'typeVersion': 1.1, 'position': [0, 100]})

    conn = {
        'Webhook': {'main': [[gw.cn('Queue: Read')]]},
        'Daily Schedule': {'main': [[gw.cn('Queue: Read')]]},
        'Queue: Read': {'main': [[gw.cn('Sites: Read Registry')]]},
        'Sites: Read Registry': {'main': [[gw.cn('Queue: Pick')]]},
        'Queue: Pick': {'main': [[gw.cn('Route')]]},
        # 予定の実行で処理する行がなければ、ここで終える（true は先へつながない）。
        'Daily: Idle?': {'main': [[], [gw.cn('Queue: Recheck')]]},
        'Queue: Recheck': {'main': [[gw.cn('Map Variables')]]},
        'Map Variables': {'main': [[gw.cn('Queue: Claim')]]},
        'Queue: Claim': {'main': [[gw.cn('Queue: Start')]]},
        'Queue: Start': {'main': [[gw.cn('Route')]]},
        # 最後の出力は、どの行き先にも当たらない値（fallback）。Usage: Rows が止める。
        'Route': {'main': [[gw.cn(target)] for _, target in ROUTES] + [[gw.cn('Usage: Rows')]]},
        'LLM: Build': {'main': [[gw.cn('Route')]]},
        'ARBW: Article List': {'main': [[gw.cn('LLM: Build')]]},
        'LLM: Gemini': {'main': [[gw.cn('LLM: Parse')]]},
        'LLM: OpenAI': {'main': [[gw.cn('LLM: Parse')]]},
        'LLM: OpenAI Image': {'main': [[gw.cn('LLM: Parse')]]},
        'LLM: Parse': {'main': [[gw.cn('Route')]]},
        'LLM: Wait': {'main': [[gw.cn('LLM: Build')]]},
        'P6: List Reference Images': {'main': [[gw.cn('P6: References')]]},
        'P6: Download Reference Images': {'main': [[gw.cn('P6: References')]]},
        'P6: References': {'main': [[gw.cn('Route')]]},
        'WP: Prepare Media': {'main': [[gw.cn('WP: Upload Media')]]},
        'WP: Upload Media': {'main': [[gw.cn('WP: Collect')]]},
        'WP: Collect': {'main': [[gw.cn('Route')]]},
        'WP: Create Post': {'main': [[gw.cn('Article: Finish')]]},
        'Article: Finish': {'main': [[gw.cn('Route')]]},
        'Queue: Update': {'main': [[gw.cn('Usage: Rows')]]},
        'Usage: Rows': {'main': [[gw.cn('Usage: Write')]]},
        'Usage: Write': {'main': [[gw.cn('Run: End')]]},
        'Run: End': {'main': [[gw.cn('Route')]]},
        # 1 記事終えたら、キューを読み直して次の 1 行へ（Queue: Pick が、この実行で扱った行を除く）。
        'Discord: Notify Success': {'main': [[gw.cn('Queue: Read')]]},
        'Read Draft': {'main': [[gw.cn('Draft From File')]]},
        'Draft From File': {'main': [[gw.cn('P6: References')]]},
        'Draft: To File': {'main': [[gw.cn('Draft: Write')]]},
        'Draft: Write': {'main': [[gw.cn('Draft: Saved')]]},
        'Draft: Saved': {'main': [[gw.cn('Route')]]},
        'Error Trigger': {'main': [[gw.cn('Discord: Notify Error')]]},
        'R3: Input': {'main': [[gw.cn('Sites: Read Registry')]]},
    }
    w = gw.wf(WORKFLOW_NAME, nodes, conn, WORKFLOW_ID, [{'id': 'SHAMANwfTag00001', 'name': 'shaman'}], False)
    w['settings'] = dict(w['settings'], saveDataSuccessExecution='all', saveDataErrorExecution='all',
                         saveManualExecutions=True, timezone='Asia/Tokyo')
    return w


if __name__ == '__main__':
    os.makedirs(gw.OUT, exist_ok=True)
    with open(os.path.join(gw.OUT, FILENAME), 'w', encoding='utf-8') as f:
        json.dump(buildLeanWorkflow(), f, indent=2, ensure_ascii=False)
    print('Generated: ' + FILENAME)
