'use strict';
/**
 * SHAMAN の本番（workflows/SHAMAN_Lean.json）の、行き先（route）と使用量の扱いの試験。
 * 各工程の中身（プロンプト・解析）は本番の試験が見る。ここでは組み方だけを見る。
 */
const vm = require('vm');
const path = require('path');
const fs = require('fs');

const WF = JSON.parse(fs.readFileSync(path.join(__dirname, '../../workflows/SHAMAN_Lean.json'), 'utf8'));
const ROUTE_NAMES = WF.nodes.find(n => n.name === 'Route').parameters.rules.values.map(r => r.outputKey);
const OUT = Object.fromEntries(ROUTE_NAMES.map((r, i) => [r, i]));

/**
 * refs[name] = 出力0の json の配列、{ outputs: { 番号: [json] }, isExecuted }、
 * または実行回ごとの { runs: [{ 番号: [json] }, ...] }。runIndex を省くか -1 なら最後の実行回（n8n と同じ）。
 * 出力の番号は、その実行回にその出力が無ければ空になる（n8n と同じ）。
 */
async function run(nodeName, inputs, refs = {}, { prevNode = 'Route', binaries = [], overrideCode } = {}) {
  const node = WF.nodes.find(n => n.name === nodeName);
  if (!node) throw new Error('no node ' + nodeName);
  const items = inputs.map((j, i) => (binaries[i] ? { json: j, binary: { data: binaries[i] } } : { json: j }));
  const $ = (name) => {
    const ref = refs[name];
    if (ref === undefined) throw new Error('unexpected $(' + name + ')');
    const runs = Array.isArray(ref) ? [{ 0: ref }] : ref.runs || [ref.outputs || {}];
    const pick = (r) => {
      const run = r === undefined || r === -1 ? runs[runs.length - 1] : runs[r];
      if (!run) throw new Error('no run ' + r + ' of ' + name);
      return run;
    };
    const list = (o, r) => (pick(r)[o || 0] || []).map(json => ({ json }));
    return {
      isExecuted: Array.isArray(ref) ? true : (ref.isExecuted !== undefined ? Boolean(ref.isExecuted) : true),
      first: (o, r) => list(o, r)[0],
      all: (o, r) => list(o, r),
    };
  };
  const ctx = vm.createContext({
    $input: { all: () => items, first: () => items[0], item: items[0] },
    $, $execution: { id: '777' }, $prevNode: { name: prevNode }, console, JSON, Math, Date, Error, Array, Object, String, Number,
    Boolean, RegExp, Promise, Buffer,
  });
  const fn = new vm.Script(`(async function () {\n${overrideCode || node.parameters.jsCode}\n})`).runInContext(ctx);
  const helpers = { getBinaryDataBuffer: async (i) => Buffer.from('img' + i) };
  const out = await fn.call({ helpers });
  return out.map(it => it.json);
}

const MV = { rowIndex: 5, siteId: 'example.com', KEYWORD: 'テスト', STATUS: '待機中', pipelineStartedAt: 't0' };

describe('Queue: Start', () => {
  test('確保できたら P1 から始める', async () => {
    const [out] = await run('Queue: Start', [{ row_number: 5 }], { 'Map Variables': [MV] });
    expect(out).toMatchObject({ route: 'build', llmStep: 'P1', usageRows: [], rowIndex: 5 });
  });
  test('画像エラーの行は途中保存を読む', async () => {
    const [out] = await run('Queue: Start', [{ row_number: 5 }], { 'Map Variables': [{ ...MV, STATUS: '画像エラー' }] });
    expect(out.route).toBe('readDraft');
  });
  test('確保の書き込みが 0 行なら止める', async () => {
    await expect(run('Queue: Start', [{}], { 'Map Variables': [MV] })).rejects.toThrow('SHAMAN_RUN_NG');
  });
});

describe('LLM: Build', () => {
  const data = { ...MV, OPTION1: '結論', p1Knowledge: '## 関連キーワード\nA', usageRows: [{ '工程': 'P1' }] };
  test('工程の提供元へ送り、使用量を引き継ぐ', async () => {
    const [p2] = await run('LLM: Build', [{ ...data, llmStep: 'P2' }]);
    expect(p2).toMatchObject({ route: 'gemini', llmStep: 'P2', usageRows: [{ '工程': 'P1' }] });
    expect(typeof p2.requestBody).toBe('string');
    expect(typeof p2.apiRequestedAt).toBe('number');
    const [p3] = await run('LLM: Build', [{ ...data, llmStep: 'P3', outlineText: '## a' }]);
    expect(p3.route).toBe('openai');
  });
  test('ARBW published list is fetched once and only same-site candidates reach P3', async () => {
    const prior = {...data, llmStep:'P3', needsLinkCandidates:true, outlineText:'## a', targetWpPostId:1954};
    const [req] = await run('LLM: Build',[prior]);
    expect(req).toEqual({operation:'article_list'});
    const results = [
      {site_id:'example.com',wp_post_id:'1',title:'Allowed',url:'https://example.com/1'},
      {site_id:'other.example',wp_post_id:'2',title:'Other site',url:'https://other.example/2'},
      {site_id:'example.com',wp_post_id:'1954',title:'Original',url:'https://example.com/1954'}
    ];
    const [out] = await run('LLM: Build',[{status:200,response:{result_count:results.length,results}}],{'LLM: Parse':[prior]},{prevNode:'ARBW: Article List'});
    expect(out).toMatchObject({route:'openai',p1Knowledge:prior.p1Knowledge,usageRows:prior.usageRows,needsLinkCandidates:false,arbwListStatus:'ok'});
    expect(out.requestBody).toContain('https://example.com/1');
    expect(out.requestBody).not.toContain('https://other.example/2');
    expect(out.requestBody).not.toContain('https://example.com/1954');
    const [failed] = await run('LLM: Build',[{status:500}],{'LLM: Parse':[{...prior,r3External:true}]},{prevNode:'ARBW: Article List'});
    expect(failed).toMatchObject({route:'fail',usageRows:prior.usageRows});
  });
  test('組み立てに失敗したら fail へ（使用量は残す）', async () => {
    const [out] = await run('LLM: Build', [{ ...data, llmStep: 'P2', processType: 'rewrite' }]);
    expect(out).toMatchObject({ route: 'fail', usageRows: [{ '工程': 'P1' }] });
    expect(out.fatalError).toContain('R3_PLAN_REQUIRED');
  });
  test('知らない工程は止める', async () => {
    await expect(run('LLM: Build', [{ ...data, llmStep: 'PX' }])).rejects.toThrow('工程');
  });
});

describe('P3 length gate (owner 12/09 19:49)', () => {
  test.each([[4999,'P4'],[5000,'P5'],[5001,'P5']])('new body length %i routes to %s', async (length, step) => {
    const html = '<h1>タイトルは本文に数えない</h1><h2>章</h2><p>' + '漢'.repeat(length-2) + '𠮷 &nbsp; \n　</p>';
    const built = {...MV,llmStep:'P3',usageRows:[],apiRequestedAt:Date.now(),requestBody:'{}',MODEL_P3:'gpt-6.2-sol'};
    const response = {status:'completed',output:[{type:'message',content:[{type:'output_text',text:html}]}],usage:{input_tokens:3,output_tokens:4,total_tokens:7}};
    const [out] = await run('LLM: Parse',[response],{'LLM: Build':[built],'Map Variables':[MV]});
    expect(out).toMatchObject({route:'build',llmStep:step,p3Characters:length});
    expect(out.usageRows.map(r=>r['工程'])).toEqual(['P3']);
    if(step==='P5') expect(out.articleHtml).toBe(html);
  });
  test('legacy R3 rewrite remains on P4 even at 5000+', async () => {
    const html='<h2>章</h2><p>'+'文'.repeat(5000)+'</p>';
    const built={...MV,llmStep:'P3',processType:'rewrite',r3External:true,usageRows:[],apiRequestedAt:Date.now(),requestBody:'{}',MODEL_P3:'gpt-6.2-sol'};
    const response={status:'completed',output:[{type:'message',content:[{type:'output_text',text:html}]}],usage:{input_tokens:3,output_tokens:4,total_tokens:7}};
    const [out]=await run('LLM: Parse',[response],{'LLM: Build':[built],'Map Variables':[MV]});
    expect(out).toMatchObject({route:'build',llmStep:'P4',p3Characters:5001});
  });
});

describe('LLM: Parse', () => {
  const built = { ...MV, llmStep: 'P2', p2Attempt: 1, usageRows: [{ '工程': 'P1' }], apiRequestedAt: Date.now() - 10,
                  requestBody: '{"model":"m"}', geminiModel: 'gemini-x' };
  const refs = { 'LLM: Build': [built], 'Map Variables': [MV] };
  test('API の失敗は fail へ。この回の使用量の行も足す', async () => {
    const [out] = await run('LLM: Parse', [{ error: { message: 'timeout' } }], refs);
    expect(out.route).toBe('fail');
    expect(out.usageRows).toHaveLength(2);
    expect(out.usageRows[1]).toMatchObject({ '工程': 'P2', 'HTTPの状態': 0, '実行ID': '777' });
  });
  test('P2 の見出しが条件を満たさない 1 回目は、P2 をもう一度組み立てる', async () => {
    const response = { candidates: [{ content: { parts: [{ text: '## 見出し' }] }, finishReason: 'STOP' }],
                       usageMetadata: { promptTokenCount: 3, candidatesTokenCount: 4, totalTokenCount: 7 } };
    const [out] = await run('LLM: Parse', [response], refs);
    expect(out).toMatchObject({ route: 'build', llmStep: 'P2', p2Retry: true });
    expect(out.usageRows[1]).toMatchObject({ '工程': 'P2', '入力トークン': 3, '出力トークン': 4 });
  });
  test('画像なしの記事（IMAGE_TRIGGER が TRUE でない）は、P5 のあと参考画像を通らずに投稿へ', async () => {
    const p5 = { ...MV, siteConfig: { WP_URL: 'https://example.com' }, wpUrl: 'https://example.com', llmStep: 'P5',
                 usageRows: [], apiRequestedAt: Date.now(), requestBody: '{}', geminiModel: 'g',
                 articleHtml: '<h2>見出し</h2><p>本文</p>', articleTitle: 'タイトル', IMAGE_TRIGGER: 'FALSE' };
    const response = { candidates: [{ content: { parts: [{ text: 'メタの説明文です。' }] }, finishReason: 'STOP' }],
                       usageMetadata: { promptTokenCount: 1, candidatesTokenCount: 1, totalTokenCount: 2 } };
    const [out] = await run('LLM: Parse', [response], { 'LLM: Build': [p5], 'Map Variables': [MV] });
    expect(out.route).toBe('post');
    expect(out.usageRows.map(r => r['工程'])).toEqual(['P5']);
  });
  test('P6 の 429 は、待ってから作り直す（Route の wait）', async () => {
    const req = { ...MV, llmStep: 'P6', usageRows: [], apiRequestedAt: Date.now(), sectionIndex: 1, p6Attempt: 1,
                  requestBody: 'big', MODEL_IMAGE_OPENAI: 'gpt-image-2', IMAGE_QUALITY: 'medium', KEYWORD: 'k' };
    const [out] = await run('LLM: Parse', [{ statusCode: 429, body: { error: { code: 'rate_limit_exceeded' } } }],
                            { 'LLM: Build': [req], 'Map Variables': [MV] });
    expect(out).toMatchObject({ route: 'wait', llmStep: 'P6', p6RetryNeeded: 'yes' });
  });
});

const UPDATE = { prevNode: 'Queue: Update' };

describe('Usage: Rows / Run: End', () => {
  test('失敗：使用量を書く行にし、そのあと止める', async () => {
    const rows = await run('Usage: Rows', [{ route: 'fail', fatalError: 'boom', usageRows: [{ '工程': 'P1' }, { '工程': 'P2' }] }],
                           { 'Map Variables': [MV] });
    expect(rows.map(r => r['工程'])).toEqual(['P1', 'P2']);
    expect(rows[0]._end.fatalError).toBe('boom');
    await expect(run('Run: End', [{ a: 1 }, { a: 2 }], { 'Usage: Rows': rows })).rejects.toThrow('boom');
  });
  test('成功：キューの書き戻しを確かめ、通知へ記事の内容を渡す', async () => {
    const done = { articleTitle: 'T', wpPostId: 9, usageRows: [{ '工程': 'P1' }], queueValues: {} };
    const rows = await run('Usage: Rows', [{ row_number: 5 }], { 'Article: Finish': [done], 'Map Variables': [MV] }, UPDATE);
    expect(rows[0]._end.fatalError).toBeNull();
    const [summary] = await run('Run: End', [{ '工程': 'P1' }], { 'Usage: Rows': rows });
    expect(summary).toMatchObject({ articleTitle: 'T', wpPostId: 9, usageError: null });
    expect(summary.usageRows).toBeUndefined();
  });
  test('書き戻せなければ、使用量は書いてから止める（WP 投稿 ID を出す）', async () => {
    const done = { wpPostId: 9, usageRows: [{ '工程': 'P1' }] };
    const rows = await run('Usage: Rows', [{}], { 'Article: Finish': [done], 'Map Variables': [MV] }, UPDATE);
    expect(rows).toHaveLength(1);
    expect(rows[0]._end.fatalError).toContain('WP 投稿 ID: 9');
  });
  test('使用量を書けなければ、止めずに通知に出す（WP 投稿 ID 付き）', async () => {
    const done = { wpPostId: 9, usageRows: [{ '工程': 'P1' }, { '工程': 'P2' }] };
    const rows = await run('Usage: Rows', [{ row_number: 5 }], { 'Article: Finish': [done], 'Map Variables': [MV] }, UPDATE);
    const [err] = await run('Run: End', [{ error: { message: '429' } }], { 'Usage: Rows': rows });
    expect(err.usageError).toContain('429');
    expect(err.usageError).toContain('WP 投稿 ID: 9');
    const [short] = await run('Run: End', [{ '工程': 'P1' }], { 'Usage: Rows': rows });
    expect(short.usageError).toContain('1 行です（2 行のはず）');
    const [empty] = await run('Run: End', [{}], { 'Usage: Rows': rows });
    expect(empty.usageError).toContain('0 行です');
  });
  test('失敗の記事で使用量も書けなければ、両方を出して止める', async () => {
    const rows = await run('Usage: Rows', [{ route: 'fail', fatalError: 'boom', wpPostId: 3 }], { 'Map Variables': [MV] });
    await expect(run('Run: End', [{ error: { message: 'sheets down' } }], { 'Usage: Rows': rows }))
      .rejects.toThrow(/boom \/ API使用量を書けません: sheets down \/ WP 投稿 ID: 3/);
  });
  test('Route の行き先に無い値は止める', async () => {
    const rows = await run('Usage: Rows', [{ route: 'nowhere' }], { 'Map Variables': [MV] });
    expect(rows[0]._end.fatalError).toContain('行き先「nowhere」');
  });
  test('Route から行き先の無い item が来たら、前の記事の Article: Finish を読まずに止める', async () => {
    // 'Article: Finish' を refs に入れない：読めば unexpected $ で落ちる。
    const rows = await run('Usage: Rows', [{ KEYWORD: 'x' }], { 'Map Variables': [MV] });
    expect(rows[0]._end.fatalError).toContain('行き先「undefined」');
  });
  test('API を呼ばなかった記事も 1 行残す', async () => {
    const rows = await run('Usage: Rows', [{ route: 'fail', fatalError: 'x' }], { 'Map Variables': [MV] });
    expect(rows[0]).toMatchObject({ '工程': '（API の呼び出しなし）', 'キューの行': 5 });
  });
});

describe('Draft', () => {
  const routed = (json) => ({ 'Route': { outputs: { [OUT.saveDraft]: [json] } } });
  test('中断の保存のあとは止める', async () => {
    const [out] = await run('Draft: Saved', [{}], routed({ draftAbort: true, abortMessage: 'up', draftFile: 'f' }));
    expect(out).toMatchObject({ route: 'fail' });
    expect(out.fatalError).toContain('途中保存: f');
  });
  test('通常の保存は「画像エラー」で終える', async () => {
    const [out] = await run('Draft: Saved', [{}], routed({ draftAbort: false, draftFile: 'f', p6Status: 'x' }));
    expect(out).toMatchObject({ route: 'finish', p6Status: 'image_error', articleDraftFile: 'f' });
  });
  test('保存に失敗したら「エラー」で終える', async () => {
    const [out] = await run('Draft: Saved', [{ error: { message: 'disk' } }], routed({ draftAbort: false, draftFile: 'f' }));
    expect(out).toMatchObject({ route: 'finish', p6Status: 'draft_save_error' });
  });
  test('途中保存を読めなければ「エラー」で終える', async () => {
    const [out] = await run('P6: References', [{ error: { message: 'no file' } }], { 'Map Variables': [MV] }, {prevNode:'Draft From File'});
    expect(out).toMatchObject({ route: 'finish', p6Status: 'draft_load_error' });
  });
  test('読めたら参考画像の読み込みから再開する', async () => {
    const saved = JSON.stringify({ siteId: 'example.com', KEYWORD: 'テスト', articleHtml: '<p>a</p>' });
    const [out] = await run('P6: References', [{ data: saved }], { 'Map Variables': [MV] }, {prevNode:'Draft From File'});
    expect(out).toMatchObject({ route: 'refs', IMAGE_TRIGGER: 'TRUE', articleHtml: '<p>a</p>' });
  });
});

describe('merged draft and reference output equivalence', () => {
  const code = WF.nodes.find(n => n.name === 'P6: References').parameters.jsCode;
  const former = name => code.split('// BEGIN original ' + name + '\n')[1].split('\n// END original ' + name)[0];
  test.each([
    [{error:{message:'no file'}},'Draft From File'],
    [{data:JSON.stringify({siteId:'example.com',KEYWORD:'テスト',articleHtml:'<p>a</p>'})},'Draft From File'],
    [{...MV,route:'refs',imgFolderId:''},'Route'],
    [{...MV,route:'refs',imgFolderId:'folder-1'},'Route']
  ])('merged branch preserves complete old output: %p', async (item, prevNode) => {
    const name = prevNode === 'Draft From File' ? 'Draft: Load' : 'P6: References';
    const refs = {'Map Variables':[MV]};
    expect(await run('P6: References',[item],refs,{prevNode})).toEqual(
      await run('P6: References',[item],refs,{prevNode,overrideCode:former(name)}));
  });
});

describe('P6: References', () => {
  const FOLDER = 'folder-1';
  const data = { ...MV, imgFolder: 'example.com', imgFolderId: FOLDER, articleHtml: '<p>a</p>' };
  const LIST = { prevNode: 'P6: List Reference Images' };
  const folderRow = { id: FOLDER, name: 'example.com', mimeType: 'application/vnd.google-apps.folder' };
  const files = [{ id: 'a', name: 'a.png', mimeType: 'image/png' }, { id: 'b', name: 'b.png', mimeType: 'image/png' }];
  const bin = (name) => ({ mimeType: 'image/png', fileName: name });
  // 前の記事（別のデータ）が、同じ実行の前の回に Route の refs を通っている。
  const OLD = { ...data, KEYWORD: '前の記事', imgFolderId: 'old-folder' };
  const routeRuns = (...runs) => ({ 'Route': { runs } });

  test('フォルダー ID が無ければ、一覧もダウンロードも通らずに P6A へ（入力の item を使う）', async () => {
    const [out] = await run('P6: References', [{ ...data, imgFolderId: '', route: 'refs' }]);
    expect(out).toMatchObject({ route: 'build', llmStep: 'P6A', referenceImages: [], imageReferenceNote: '参照画像なし（フォルダ無し）' });
  });
  test('フォルダー ID があれば、記事のデータを持って一覧へ', async () => {
    const [out] = await run('P6: References', [{ ...data, route: 'refs' }]);
    expect(out).toMatchObject({ route: 'list', KEYWORD: 'テスト', imgFolderId: FOLDER });
  });

  // Route の実行回：[前の記事の refs, 今の記事の refs, 今の記事の list]。最後の実行回には refs の出力が無い。
  const afterList = routeRuns({ [OUT.refs]: [OLD] }, { [OUT.refs]: [data] }, { [OUT.list]: [{ ...data, route: 'list' }] });
  test('一覧のあと：最後の Route の list の出力から、今の記事のデータを読む', async () => {
    const [out] = await run('P6: References', [folderRow], afterList, LIST);
    expect(out).toMatchObject({ route: 'build', llmStep: 'P6A', KEYWORD: 'テスト', imageReferenceNote: '参照画像なし（0枚）' });
  });
  test('フォルダーが一覧に無ければ止める（見えない・ID 違い）', async () => {
    const [out] = await run('P6: References', [{}], afterList, LIST);
    expect(out.route).toBe('fail');
    expect(out.fatalError).toContain('SHAMAN_DRIVE_IMG_ACCESS_LOST');
  });
  test('一覧の失敗は止める', async () => {
    const [out] = await run('P6: References', [{ error: { message: '403' } }], afterList, LIST);
    expect(out.fatalError).toContain('一覧を取れません: 403');
  });
  test('画像があれば、記事のデータを付けて 1 枚ずつダウンロードへ', async () => {
    const out = await run('P6: References', [folderRow, ...files], afterList, LIST);
    expect(out.map(o => [o.id, o.route, o.KEYWORD])).toEqual([['a', 'download', 'テスト'], ['b', 'download', 'テスト']]);
  });

  // Route の実行回：[前の記事の refs, 今の記事の refs, list, download]。
  const toDownload = files.map(f => ({ ...data, ...f, route: 'download' }));
  const afterDownload = routeRuns({ [OUT.refs]: [OLD] }, { [OUT.refs]: [data] }, { [OUT.list]: [{ ...data, route: 'list' }] },
                                  { [OUT.download]: toDownload });
  const DL = (binaries) => ({ prevNode: 'P6: Download Reference Images', binaries });
  test('ダウンロードのあと：最後の Route の download の出力から、今の記事のデータを読む', async () => {
    const [out] = await run('P6: References', [{}, {}], afterDownload, DL([bin('b.png'), bin('a.png')]));
    expect(out).toMatchObject({ route: 'build', llmStep: 'P6A', KEYWORD: 'テスト', imgFolderId: FOLDER, imageReferenceNote: '' });
    expect(out.referenceImages.map(r => r.file)).toEqual(['a.png', 'b.png']);
    expect(out.id).toBeUndefined();
  });
  test('1 枚でも失敗したら止める', async () => {
    const [out] = await run('P6: References', [{}, { error: { message: 'timeout' } }], afterDownload, DL([bin('a.png')]));
    expect(out.route).toBe('fail');
    expect(out.fatalError).toContain('ダウンロードに失敗: b.png / timeout');
  });
  test('記事のデータが届いていなければ止める（取り違えて進まない）', async () => {
    const stale = routeRuns({ [OUT.refs]: [data] });  // 最後の実行回に list の出力が無い
    await expect(run('P6: References', [folderRow], stale, LIST)).rejects.toThrow('記事のデータが届いていません');
  });
});

describe('Queue: Pick', () => {
  const STATUS = 'STATUS\n【自動】', RUN = '実行ID\n【自動】', SITE = 'SITE_ID\n（必須）\nサイト識別子',
        KEY = 'KEYWORD\n（必須）\nフォーカスキーワード';
  const row = (n, extra) => ({ row_number: n, [SITE]: 'example.com', [KEY]: 'kw' + n, [STATUS]: '待機中', ...extra });
  const refs = (queue, { handled = false, scheduled = false, recover = null } = {}) => ({
    'Queue: Read': queue,
    'R3: Input': { outputs: {}, isExecuted: false },
    'Webhook': { outputs: { 0: [{ body: recover === null ? {} : { recover: { executionId: recover } } }] }, isExecuted: !scheduled },
    'Daily Schedule': { outputs: {}, isExecuted: scheduled },
    'Discord: Notify Success': { outputs: {}, isExecuted: handled },
  });
  const registry = [{ SITE_ID: 'example.com' }];
  test('1 行だけ選ぶ', async () => {
    const out = await run('Queue: Pick', registry, refs([row(4), row(5)]));
    expect(out.map(o => o.rowIndex)).toEqual([4]);
  });
  test('この実行で扱った行は選ばない', async () => {
    const out = await run('Queue: Pick', registry, refs([row(4, { [STATUS]: '画像エラー', [RUN]: '777' }), row(5)], { handled: true }));
    expect(out.map(o => o.rowIndex)).toEqual([5]);
  });
  test('1 記事以上終えて残りが無ければ、正常に終える', async () => {
    const [out] = await run('Queue: Pick', registry, refs([row(4, { [STATUS]: '完了' })], { handled: true }));
    expect(out).toMatchObject({ shamanScheduledNoWork: true });
  });
  test('最初から 0 件なら止める（本番と同じ）', async () => {
    await expect(run('Queue: Pick', registry, refs([row(4, { [STATUS]: '完了' })]))).rejects.toThrow('処理対象が0件');
  });
  test('止まった行の再開：処理中・その実行の ID・WP 投稿 ID が空の行だけを拾う（待機中の行は拾わない）', async () => {
    const WP = 'WP_POST_ID\n【自動】';
    const queue = [row(4), row(5, { [STATUS]: '処理中', [RUN]: '3990' }), row(6, { [STATUS]: '処理中', [RUN]: '3990', [WP]: '12' }),
                   row(7, { [STATUS]: '処理中', [RUN]: '4335' })];
    const out = await run('Queue: Pick', registry, refs(queue, { recover: '3990' }));
    expect(out.map(o => o.rowIndex)).toEqual([5]);
  });
  test('止まった行の再開：やり直した行を終えたら、ほかの待機中の行は拾わずに終える', async () => {
    const queue = [row(4), row(5, { [STATUS]: '完了', [RUN]: '777' })];
    const [out] = await run('Queue: Pick', registry, refs(queue, { recover: '3990', handled: true }));
    expect(out).toMatchObject({ shamanScheduledNoWork: true });
    expect(out.shamanRun.rows.map(r => r.row)).toEqual([5]);
  });
  test('予定の実行は 1 記事で終える', async () => {
    const [out] = await run('Queue: Pick', registry, refs([row(5)], { handled: true, scheduled: true }));
    expect(out).toMatchObject({ shamanScheduledNoWork: true });
  });
  test('終えるときに、この実行が確保した行の結果（shamanRun）を返す', async () => {
    const queue = [row(4, { [STATUS]: '完了', [RUN]: '777', 'WP_POST_ID\n【自動】': '91' }),
                   row(5, { [STATUS]: '完了', [RUN]: '777', 'WP_POST_ID\n【自動】': '92' }), row(6, { [STATUS]: '完了', [RUN]: '1' })];
    const [ok] = await run('Queue: Pick', registry, refs(queue, { handled: true }));
    expect(ok.shamanRun).toMatchObject({ ok: true, workflow: 'production', executionId: '777' });
    expect(ok.shamanRun.rows.map(r => [r.row, r.wpPostId])).toEqual([[4, '91'], [5, '92']]);
    queue[1] = row(5, { [STATUS]: '画像エラー', [RUN]: '777' });
    const [ng] = await run('Queue: Pick', registry, refs(queue, { handled: true }));
    expect(ng.shamanRun).toMatchObject({ ok: false, reason: '1 / 2 行が完了していません' });
  });
});

describe('Map Variables（確保の直前の照合）', () => {
  const STATUS = 'STATUS\n【自動】', SITE = 'SITE_ID\n（必須）\nサイト識別子', KEY = 'KEYWORD\n（必須）\nフォーカスキーワード';
  const picked = { row_number: 4, rowIndex: 4, siteId: 'example.com', siteConfig: { WP_URL: 'https://example.com' },
                   [SITE]: 'example.com', [KEY]: 'kw4', [STATUS]: '待機中' };
  const fresh = (extra) => ({ row_number: 4, [SITE]: 'example.com', [KEY]: 'kw4', [STATUS]: '待機中', ...extra });
  const refs = { 'Queue: Pick': [picked], 'Webhook': { outputs: { 0: [{ body: {} }] } } };
  test('読み直した行が同じなら、確保する値を作る', async () => {
    const [mv] = await run('Map Variables', [fresh()], refs);
    expect(mv).toMatchObject({ rowIndex: 4, siteId: 'example.com', KEYWORD: 'kw4' });
  });
  test('KEYWORD が変わっていたら止める（行が動いた・人が変えた）', async () => {
    await expect(run('Map Variables', [fresh({ [KEY]: 'other' })], refs)).rejects.toThrow('一致しません');
  });
  test('STATUS がもう確保できない値なら止める（別の実行が確保した）', async () => {
    await expect(run('Map Variables', [fresh({ [STATUS]: '処理中' })], refs)).rejects.toThrow('処理しません');
  });
  test('待機中で選んだ行が、画像エラーに変わっていたら止める', async () => {
    await expect(run('Map Variables', [fresh({ [STATUS]: '画像エラー' })], refs)).rejects.toThrow('STATUS が、選んだとき（待機中）から「画像エラー」に変わりました');
  });
  test('画像エラーで選んだ行が、待機中に変わっていたら止める', async () => {
    const r2 = { ...refs, 'Queue: Pick': [{ ...picked, [STATUS]: '画像エラー' }] };
    await expect(run('Map Variables', [fresh({ [STATUS]: '待機中' })], r2)).rejects.toThrow('STATUS が、選んだとき（画像エラー）から「待機中」に変わりました');
  });
  test('画像エラーのまま変わっていなければ確保する', async () => {
    const r2 = { ...refs, 'Queue: Pick': [{ ...picked, [STATUS]: '画像エラー' }] };
    const [mv] = await run('Map Variables', [fresh({ [STATUS]: '画像エラー' })], r2);
    expect(mv.STATUS).toBe('画像エラー');
  });
  test('行が見つからなければ止める', async () => {
    await expect(run('Map Variables', [{ row_number: 9 }], refs)).rejects.toThrow('見つかりません');
  });
  test('止まった行の再開：処理中のまま変わっていなければ確保する（P1 から作り直す）', async () => {
    const RUN = '実行ID\n【自動】';
    const r2 = { 'Queue: Pick': [{ ...picked, [STATUS]: '処理中', [RUN]: '3990' }],
                 'Webhook': { outputs: { 0: [{ body: { recover: { executionId: '3990' } } }] } } };
    const [mv] = await run('Map Variables', [fresh({ [STATUS]: '処理中', [RUN]: '3990' })], r2);
    expect(mv.STATUS).toBe('処理中');
    const [start] = await run('Queue: Start', [{ row_number: 4 }], { 'Queue: Claim': [{ row_number: 4 }], 'Map Variables': [mv] });
    expect(start).toMatchObject({ route: 'build', llmStep: 'P1' });
  });
  test('止まった行の再開：別の実行が確保し直していたら止める', async () => {
    const RUN = '実行ID\n【自動】';
    const r2 = { 'Queue: Pick': [{ ...picked, [STATUS]: '処理中', [RUN]: '3990' }],
                 'Webhook': { outputs: { 0: [{ body: { recover: { executionId: '3990' } } }] } } };
    await expect(run('Map Variables', [fresh({ [STATUS]: '処理中', [RUN]: '4001' })], r2)).rejects.toThrow();
  });
});


describe('Production P1 OpenAI forced search', () => {
  const data = {...MV, siteId: 'site-a.example', KEYWORD: '新規キーワード', OPTION1: '記事のスタンス', llmStep: 'P1', usageRows: []};
  const report = ['メインキーワードと検索意図', '関連キーワード', '記事に使える具体的な事実', '数値・製品仕様・固有名詞', '確認できなかった情報'].map(h => '## ' + h + '\nなし').join('\n\n');
  const complete = {id:'resp_test', status:'completed', model:'gpt-6.2-sol', usage:{input_tokens:100,output_tokens:200,total_tokens:300,input_tokens_details:{cached_tokens:20}},
    output:[{type:'web_search_call',status:'completed',action:{type:'search',sources:[{url:'https://example.com/primary'}]}},
      {type:'message',role:'assistant',content:[{type:'output_text',text:report,annotations:[{type:'url_citation',url:'https://example.com/primary',title:'Primary',start_index:0,end_index:3}]}]}]};
  test('one synchronous forced-search POST and one usage row', async () => {
    const [built] = await run('LLM: Build',[data]);
    const body=JSON.parse(built.requestBody);
    expect(body.input).toContain(data.KEYWORD);
    expect(body.input).toContain(data.OPTION1);
    expect(body).toMatchObject({model:'gpt-6.2-sol',reasoning:{effort:'medium'},max_output_tokens:16000,max_tool_calls:20,tool_choice:'required',store:false,tools:[{type:'web_search'}]});
    expect(body.background).toBeUndefined();
    expect(built.route).toBe('openai');
    const [done] = await run('LLM: Parse',[complete],{'LLM: Build':[built],'Map Variables':[data]});
    expect(done).toMatchObject({route:'build',llmStep:'P2'});
    expect(done.p1Knowledge).toContain(report);
    expect(done.researchText).toBe(report);
    expect(done.usageRows).toHaveLength(1);
    expect(done.usageRows[0]).toMatchObject({'工程':'P1','入力トークン':100,'キャッシュ読み込みトークン':20});
    expect(JSON.parse(done.usageRows[0].usage).web_search_calls).toBe(1);
    expect(done.p1Sources.sources).toHaveLength(1);
  });
  test('retain raw sources but never pass report URLs to P2', async () => {
    const [built] = await run('LLM: Build',[data]);
    const raw = report.replace('## 記事に使える具体的な事実\nなし', '## 記事に使える具体的な事実\n- [1] [メーカー公式](https://example.com/primary) https://example.com/spec www.example.com/item');
    const response = {...complete, output:[complete.output[0],{...complete.output[1],content:[{...complete.output[1].content[0],text:raw}]}]};
    const [done] = await run('LLM: Parse',[response],{'LLM: Build':[built],'Map Variables':[data]});
    expect(done.researchText).toBe(raw);
    expect(done.p1Knowledge).toContain('メーカー公式');
    expect(done.p1Knowledge).not.toMatch(/https?:\/\/|www\./i);
    expect(done.p1Sources.sources[0].url).toBe('https://example.com/primary');
    const [p2] = await run('LLM: Build',[done]);
    expect(p2.requestBody).not.toMatch(/https?:\/\/example\.com|www\.example\.com/);
  });
  test('HTTP failure reason survives in usage and fatalError', async () => {
    const [built] = await run('LLM: Build',[data]);
    const [out] = await run('LLM: Parse',[{error:{message:'503 Service Unavailable'}}],{'LLM: Build':[built],'Map Variables':[data]});
    expect(out.route).toBe('fail');
    expect(out.fatalError).toContain('503 Service Unavailable');
    expect(JSON.parse(out.usageRows[0].usage).error).toBe('503 Service Unavailable');
  });
  test('missing citations or terminal failure stops without another paid request', async () => {
    const [built] = await run('LLM: Build',[data]);
    const refs={'LLM: Build':[built],'Map Variables':[data]};
    for (const res of [{...complete,output:[]},{id:'resp_test',status:'failed'}, {...complete,id:'resp_bad',output:[]}]) {
      const [out] = await run('LLM: Parse',[res],refs);
      expect(out.route).toBe('fail');
      expect(out.usageRows).toHaveLength(1);
    }
  });
});


describe('S01 OPTION1 live Lean API request', () => {
});


describe('S02 external knowledge gate', () => {
  const requestId = '12345678-1234-4234-8234-123456789abc';
  const knowledge = ['メインキーワードと検索意図', '関連キーワード', '記事に使える具体的な事実',
    '数値・製品仕様・固有名詞', '確認できなかった情報', '情報源'].map(h => '## ' + h + '\n既定のナレッジ').join('\n\n');
  const req = { requestId, siteId: 'site-a.example', processType: 'rewrite', targetWpPostId: 1954,
    keyword: 'アジング ジグ単 ロッド', option1: '筆者の結論', knowledge, rewritePlan: '承認済み改修計画', imageTrigger: true };
  const registry = [{ SITE_ID: 'site-a.example' }];
  const entry = async (requests, siteRows = registry) => (await run('Queue: Pick', siteRows,
    { 'R3: Input': requests }))[0];

  test('rewrite starts at P2; does not read queue or trust caller model and destination', async () => {
    const out = await entry([{ ...req, llmStep: 'P1', route: 'post', wpUrl: 'https://attacker.example',
      MODEL_P3: 'other-model', rowIndex: 1, usageRows: [{ bogus: true }] }]);
    expect(out).toMatchObject({ requestId, r3External: true, processType: 'rewrite', targetWpPostId: 1954,
      llmStep: 'P2', route: 'build', rowIndex: null, OPTION1: req.option1, p1Knowledge: knowledge,
      p1ResearchStatus: '外部ナレッジ（RCAO）', wpUrl: 'https://site-a.example', usageRows: [],
      AUTHOR: 'サンプル筆者', MODEL_P3: 'gpt-6.2-sol' });
    const [p2] = await run('LLM: Build', [out]);
    expect(p2.route).toBe('gemini');
    expect(p2.requestBody).toContain(req.rewritePlan);
    expect(p2.requestBody).toContain(req.option1);
  });
  test('new article has no rewrite target or plan; optional fields are explicit', async () => {
    const { targetWpPostId, rewritePlan, ...rest } = req;
    const out = await entry([{ ...rest, processType: 'new', author: '別名', firstPerson: '私', imageTrigger: true }]);
    expect(out).toMatchObject({ llmStep: 'P2', processType: 'new', targetWpPostId: null, rewritePlan: '',
      AUTHOR: '別名', FIRSTPERSON: '私', IMAGE_TRIGGER: 'TRUE' });
  });
  test.each([
    [{ requestId: 'bad' }, 'R3_INVALID_REQUEST_ID'],
    [{ option1: ' ' }, 'R3_REQUIRED_FIELD'],
    [{ keyword: null }, 'R3_REQUIRED_FIELD'],
    [{ siteId: 'attacker.example' }, 'R3_SITE_NOT_REGISTERED'],
    [{ siteId: 'https://site-a.example' }, 'R3_SITE_NOT_REGISTERED'],
    [{ processType: 'apply' }, 'R3_INVALID_PROCESS_TYPE'],
    [{ targetWpPostId: '1954' }, 'R3_INVALID_TARGET'],
    [{ targetWpPostId: -1 }, 'R3_INVALID_TARGET'],
    [{ processType: 'new' }, 'R3_INVALID_TARGET'],
    [{ rewritePlan: '' }, 'R3_PLAN_REQUIRED'],
    [{ knowledge: '## 関連キーワード\n不完全' }, 'R3_INVALID_KNOWLEDGE_HEADINGS'],
    [{ knowledge: knowledge + '\n## 情報源\n重複' }, 'R3_INVALID_KNOWLEDGE_HEADINGS'],
    [{ imageTrigger: 'maybe' }, 'R3_INVALID_IMAGE_TRIGGER'],
    [{ imageTrigger: undefined }, 'R3_IMAGE_REQUIRED'],
    [{ imageTrigger: false }, 'R3_IMAGE_REQUIRED'],
    [{ imageTrigger: 'FALSE' }, 'R3_IMAGE_REQUIRED'],
    [{ imageTrigger: null }, 'R3_INVALID_IMAGE_TRIGGER'],
    [{ imageTrigger: 1 }, 'R3_INVALID_IMAGE_TRIGGER'],
  ])('rejects invalid input before any LLM call: %p', async (change, error) => {
    const out = await entry([{ ...req, ...change }]);
    expect(out).toMatchObject({ route: 'externalResult', ok: false, stage: 'input', error, draftPostId: null });
  });
  test('rejects multiple input items and registry errors', async () => {
    expect(await entry([req, req])).toMatchObject({ ok: false, error: 'R3_INVALID_REQUEST_ID' });
    expect(await entry([req], [{ error: 'timeout' }])).toMatchObject({ requestId, ok: false, error: 'R3_REGISTRY_READ_FAILED' });
  });
  test('P2 quality failure writes the correlated usage and does not retry', async () => {
    const [built] = await run('LLM: Build', [await entry([req])]);
    const response = { candidates: [{ content: { parts: [{ text: '## 見出し' }] }, finishReason: 'STOP' }],
      usageMetadata: { promptTokenCount: 3, candidatesTokenCount: 4, totalTokenCount: 7 } };
    const [failed] = await run('LLM: Parse', [response], { 'LLM: Build': [built] });
    expect(failed.route).toBe('fail');
    expect(failed.fatalError).toContain('R3_P2_QUALITY_GATE');
    expect(failed.usageRows[0]).toMatchObject({ 'キューの行': requestId, 'SITE_ID': req.siteId, 'KEYWORD': req.keyword, '工程': 'P2' });
    const rows = await run('Usage: Rows', [failed]);
    const [out] = await run('Run: End', [{ written: true }], { 'Usage: Rows': rows });
    expect(out).toMatchObject({ route: 'externalResult', requestId, executionId: '777', ok: false, stage: 'generation', draftPostId: null });
    expect(out.error).toContain('R3_P2_QUALITY_GATE');
  });
  test.each([11, 12, 14, 17, 18, 20, 21])('shared Lean P2 gate: total %i, ordinary and RCAO paths', async (total) => {
    const text = ['## 基本の選び方', ...Array.from({length: total - 3}, (_, i) => '### 選び方その' + (i + 1)),
      '## 実践の選び方', '### 購入前の確認'].join('\n');
    const response = { candidates: [{ content: { parts: [{ text }] }, finishReason: 'STOP' }],
      usageMetadata: { promptTokenCount: 3, candidatesTokenCount: 4, totalTokenCount: 7 } };
    const external = await entry([req]);
    for (const r3External of [false, true]) {
      const [built] = await run('LLM: Build', [{ ...external, r3External }]);
      const [out] = await run('LLM: Parse', [response], { 'LLM: Build': [built] });
      if (total >= 12 && total <= 17) {
        expect(out).toMatchObject({route:'build', llmStep:'P3', outlineText:text});
      } else if (r3External) {
        expect(out.route).toBe('fail');
        expect(out.fatalError).toContain('R3_P2_QUALITY_GATE');
        expect(out.fatalError).toContain('H2は2個、H3は10〜15個、合わせて12〜17個にしてください。');
      } else {
        expect(out.llmStep).toBe('P2');
        expect(out.p2Retry).toBe(true);
      }
    }
  });
  const headings = ['見出し','説明','条件','選び方','比較'];
  const html = '<h2>見出し</h2>' + headings.slice(1).map(h=>'<h3>'+h+'</h3><p>'+'本文'.repeat(100)+'</p><ul><li>例</li></ul>').join('');
  const gemini = text => ({ candidates: [{ content: { parts: [{ text }] }, finishReason: 'STOP' }],
    usageMetadata: { promptTokenCount: 3, candidatesTokenCount: 4, totalTokenCount: 7 } });
  async function prepare(input = req) {
    const [built] = await run('LLM: Build', [{ ...await entry([input]), llmStep: 'P4', htmlContent: html }]);
    const [generated] = await run('LLM: Parse', [gemini(html)], { 'LLM: Build': [built] });
    expect(generated).toMatchObject({ route: 'build', llmStep: 'P5' });
    const [p5] = await run('LLM: Build', [generated]);
    const [post] = await run('LLM: Parse', [gemini('メタ説明')], { 'LLM: Build': [p5] });
    if (post.route !== 'refs' || input.processType !== 'rewrite') return post;
    const [refs] = await run('P6: References',[{...post,imgFolderId:''}]);
    const [analysis] = await run('LLM: Build',[refs]);
    const plan = JSON.stringify({sections:headings.map(h=>({insertionContext:h,imageDescription:'説明 '+h,altText:h}))});
    const sections = await run('LLM: Parse',[gemini(plan)],{'LLM: Build':[analysis]});
    expect(sections).toHaveLength(5);
    const images = await run('LLM: Build',sections,{'P6: References':[refs]});
    expect(images).toHaveLength(5);
    const ready = await run('LLM: Parse',images.map(()=>({statusCode:200,body:{data:[{b64_json:'aW1n'}]}})),{'LLM: Build':images});
    expect(ready).toHaveLength(5);
    expect(ready.every(x=>x.route==='upload')).toBe(true);
    const media = await run('WP: Prepare Media',ready);
    expect(media).toHaveLength(5);
    const uploads=media.map((m,i)=>({statusCode:201,body:{id:100+i,source_url:'https://site-a.example/'+i+'.jpg'}}));
    const [lookup] = await run('WP: Collect',uploads,{'LLM: Parse':ready,'WP: Prepare Media':media});
    return lookup;
  }
  const routedPost = data => ({ 'Route': { outputs: { [OUT.post]: [data] } } });
  const original = { id: 1954, type: 'post', status: 'publish', featured_media: 17, categories: [2, 9] };
  const draft = { id: 3456, type: 'post', status: 'draft', link: 'https://site-a.example/?p=3456' };
  test('S03 rewrite: GET original, POST a different draft, copy metadata and return correlated result', async () => {
    const lookup = await prepare();
    expect(lookup).toMatchObject({ route: 'post', r3Lookup: true, requestId, targetWpPostId: 1954 });
    expect(lookup.usageRows.map(r => r['工程'])).toEqual(['P4','P5','P6A',...Array(5).fill('P6')]);
    const [post] = await run('Article: Finish', [original], routedPost(lookup));
    expect(post).toMatchObject({ route: 'post', r3Lookup: false });
    const body = JSON.parse(post.wpPostBody);
    expect(body.title).toMatch(/^【リライト】元記事ID 1954 /);
    expect(body).toMatchObject({ status: 'draft', featured_media: 17, categories: [2, 9] });
    expect(body.id).toBeUndefined();
    expect((body.content.match(/<img\b/g)||[])).toHaveLength(5);
    for(let i=0;i<5;i++) expect(body.content).toContain('https://site-a.example/'+i+'.jpg');
    const [done] = await run('Article: Finish', [draft], routedPost(post));
    expect(done).toMatchObject({ route: 'externalDone', wpPostId: 3456, wpPostLink: draft.link });
    const rows = await run('Usage: Rows', [done]);
    expect(rows).toHaveLength(8);
    expect(rows.every(r => r['キューの行'] === requestId)).toBe(true);
    const [result] = await run('Run: End', rows.map(()=>({written:true})), { 'Usage: Rows': rows });
    expect(result).toMatchObject({ route: 'externalResult', requestId, executionId: '777', ok: true,
      stage: 'drafted', draftPostId: 3456, draftLink: draft.link, quality: { p4QualityIssues: null, articleStats: { h2: 1, h3: 4, h4: 0, images: 5, internalLinks: 0, externalLinks: 0, linksRemoved: 0 }, arbwListStatus: null }, error: null });
    expect(result.wpPostBody).toBeUndefined();
    const [bad] = await run('Run: End', [{ error: 'write failed' }], { 'Usage: Rows': rows });
    expect(bad).toMatchObject({ ok: false, stage: 'post', draftPostId: 3456, draftLink: draft.link });
    expect(bad.error).toContain('API使用量');
  });
  test('S03 new external article skips the original lookup and makes an ordinary draft', async () => {
    const { targetWpPostId, rewritePlan, ...rest } = req;
    const post = await prepare({ ...rest, processType: 'new', imageTrigger:false });
    expect(post).toMatchObject({ route: 'post', r3Lookup: false });
    const body = JSON.parse(post.wpPostBody);
    expect(body.status).toBe('draft');
    expect(body.title).not.toContain('【リライト】');
    expect(body.featured_media).toBeUndefined();
    const [done] = await run('Article: Finish', [draft], routedPost(post));
    expect(done).toMatchObject({ route: 'externalDone', wpPostId: 3456 });
  });
  test.each([{ id: 999 }, { status: 'draft' }, { type: 'page' }, { featured_media: -1 }, { categories: null },
    { categories: ['2'] }, { error: { message: '403' } }])('S03 refuses an invalid original without POST: %p', async change => {
    const lookup = await prepare();
    const [failed] = await run('Article: Finish', [{ ...original, ...change }], routedPost(lookup));
    expect(failed).toMatchObject({ route: 'fail' });
    expect(failed.fatalError).toContain('R3_ORIGINAL_POST_INVALID');
  });
  test.each([{ id: 1954 }, { status: 'publish' }, { type: 'page' }, { error: 'timeout' }, { link: 'https://wrong.example/?p=3456' }])
    ('S03 does not report an invalid or uncertain draft response as successful: %p', async change => {
    const lookup = await prepare();
    const [post] = await run('Article: Finish', [original], routedPost(lookup));
    const [failed] = await run('Article: Finish', [{ ...draft, ...change }], routedPost(post));
    expect(failed.route).toBe('fail');
    const rows = await run('Usage: Rows', [failed]);
    const [result] = await run('Run: End', rows.map(()=>({written:true})), { 'Usage: Rows': rows });
    expect(result).toMatchObject({ ok: false, requestId, stage: 'post' });
    expect(result.error).toContain('R3_DRAFT_POST_UNCONFIRMED');
    expect(result.draftPostId).not.toBe(1954);
  });
  test('S03 external image generation uses P6 but a section-plan failure avoids queue recovery', async () => {
    const [built] = await run('LLM: Build', [{ ...await entry([req]), llmStep:'P4', htmlContent:html }]);
    const [generated] = await run('LLM: Parse',[gemini(html)],{'LLM: Build':[built]});
    const [p5] = await run('LLM: Build',[generated]);
    const [refs] = await run('LLM: Parse',[gemini('メタ説明')],{'LLM: Build':[p5]});
    expect(refs).toMatchObject({ route: 'refs', r3External: true });
    const [p6a] = await run('LLM: Build', [{ ...refs, llmStep: 'P6A', referenceImages: [] }]);
    const [failed] = await run('LLM: Parse', [{ error: { message: 'timeout' } }], { 'LLM: Build': [p6a] });
    expect(failed).toMatchObject({ route: 'fail', requestId });
    expect(failed.fatalError).toContain('R3_IMAGE_FAILED');
  });
  test('P4 quality failure does not regenerate or post', async () => {
    const html = '<h2>見出し</h2><h3>説明</h3><p>短い</p>';
    const [built] = await run('LLM: Build', [{ ...await entry([req]), llmStep: 'P4', htmlContent: html }]);
    const response = { candidates: [{ content: { parts: [{ text: html }] }, finishReason: 'STOP' }] };
    const [out] = await run('LLM: Parse', [response], { 'LLM: Build': [built] });
    expect(out.route).toBe('fail');
    expect(out.fatalError).toContain('R3_P4_QUALITY_GATE');
  });
});

describe('S03 normal queue regression', () => {
  test('normal draft finish keeps queue values and routes to Queue: Update', async () => {
    const input = { ...MV, wpUrl: 'https://example.com', wpPostBody: '{"status":"draft"}',
      usageRows: [{ '工程': 'P5' }], articleHtml: '<p>本文</p>' };
    const [done] = await run('Article: Finish', [{ id: 21, link: 'https://example.com/?p=21' }],
      { 'Route': { outputs: { [OUT.post]: [input] } }, 'Map Variables': [MV] });
    expect(done).toMatchObject({ route: 'queueWrite', wpPostId: 21, claimKey: 't0', values: { STATUS: '完了' } });
  });
});
