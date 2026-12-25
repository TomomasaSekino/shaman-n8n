"""SHAMAN Lean（generate_workflows_lean.py）の組み方の試験。各工程のコードの中身は本番の試験が見る。"""
import json
import re

import pytest

import generate_workflows as gw
import generate_workflows_lean as lean


@pytest.fixture(scope='module')
def wf():
    return lean.buildLeanWorkflow()


@pytest.fixture(scope='module')
def by_name(wf):
    return {n['name']: n for n in wf['nodes']}


def test_at_most_40_nodes(wf):
    assert len(wf['nodes']) <= 40


def test_node_names_are_unique(wf):
    names = [n['name'] for n in wf['nodes']]
    assert len(names) == len(set(names))


def test_identity_takes_over_production(wf):
    """前の本番と同じ名前・ID・Webhook パス。配備は同じ n8n の Workflow を上書きし、実行の履歴を引き継ぐ。"""
    prod = gw.buildWorkflow()
    assert (wf['id'], wf['name']) == (lean.WORKFLOW_ID, lean.WORKFLOW_NAME) == (prod['id'], prod['name'])
    assert wf['active'] is False
    webhooks = [n['parameters']['path'] for n in wf['nodes'] if n['type'] == 'n8n-nodes-base.webhook']
    prod_paths = [n['parameters']['path'] for n in prod['nodes'] if n['type'] == 'n8n-nodes-base.webhook']
    assert webhooks == prod_paths == ['blog-pipeline-upload']


def test_webhook_requires_header_auth(by_name):
    w = by_name['Webhook']
    assert w['parameters']['authentication'] == 'headerAuth'
    assert w['credentials']['httpHeaderAuth']['name'] == 'SHAMAN / Run Webhook'


def test_executions_are_kept(wf):
    assert wf['settings']['saveDataSuccessExecution'] == 'all'
    assert wf['settings']['saveDataErrorExecution'] == 'all'


def test_connections_point_to_existing_nodes(wf, by_name):
    for src, outs in wf['connections'].items():
        assert src in by_name, src
        for branch in outs['main']:
            for c in branch:
                assert c['node'] in by_name, (src, c['node'])


def test_every_node_is_reachable(wf, by_name):
    starts = ['Webhook', 'Daily Schedule', 'Error Trigger', 'R3: Input']
    seen, todo = set(starts), list(starts)
    while todo:
        for branch in wf['connections'].get(todo.pop(), {}).get('main', []):
            for c in branch:
                if c['node'] not in seen:
                    seen.add(c['node'])
                    todo.append(c['node'])
    assert set(by_name) - seen == {'WF README'}
    assert by_name['WF README']['type'] == 'n8n-nodes-base.stickyNote'


def test_route_has_one_output_per_destination(wf, by_name):
    rules = by_name['Route']['parameters']['rules']['values']
    assert [r['outputKey'] for r in rules] == [r for r, _ in lean.ROUTES]
    assert [b[0]['node'] for b in wf['connections']['Route']['main']] == [t for _, t in lean.ROUTES] + ['Usage: Rows']
    # どの行き先にも当たらない値は、黙って捨てずに Usage: Rows へ（そこで止める）。
    assert by_name['Route']['parameters']['options']['fallbackOutput'] == 'extra'


def test_every_route_written_by_code_exists(wf):
    known = {r for r, _ in lean.ROUTES}
    for n in wf['nodes']:
        js = n['parameters'].get('jsCode', '')
        for r in re.findall(r"route: '(\w+)'", js):
            assert r in known, (n['name'], r)
    assert set(lean.STEPS[s][2] for s in lean.STEPS) <= known


def test_node_references_resolve(wf, by_name):
    """$('…') で読むノードは、このコピーにあるか、NODE_MAP で読み替える本番の名前。"""
    for n in wf['nodes']:
        for ref in re.findall(r"\$\('([^']+)'\)", n['parameters'].get('jsCode', '')):
            assert ref in by_name or ref in lean.NODE_MAP, (n['name'], ref)
    for target, _ in lean.NODE_MAP.values():
        assert target in by_name


def test_steps_reuse_production_code(by_name):
    """各工程のコードは本番が生成したものをそのまま使う（本番の改修が、生成し直すだけで入る）。"""
    _, prod = lean.prod_nodes()
    pairs = {'LLM: Build': [b for b, _, _ in lean.STEPS.values()],
             'LLM: Parse': [p for _, p, _ in lean.STEPS.values()] + ['P6: Images Ready'],
             'WP: Collect': ['WP: Collect Uploads', 'Build Updated HTML', 'Build WP Post', 'P6: Upload Abort'],
             'Article: Finish': ['Parse WP Response', 'Cleanup'],
             'Queue: Pick': ['Queue: Parse', 'Filter Rows'],
             'P6: References': ['Load Saved Article', 'Draft Unusable']}
    for lean_name, prod_names in pairs.items():
        js = by_name[lean_name]['parameters']['jsCode']
        for p in prod_names:
            assert gw.code_body(prod[p]['parameters']['jsCode']) in js, (lean_name, p)
    for const in ('P2_T2', 'P3_RAW', 'P4_RAW', 'P4_REPAIR_RAW', 'P5_RAW'):
        assert gw.js_str(getattr(gw, const)) in by_name['LLM: Build']['parameters']['jsCode'], const


def test_http_nodes_use_real_credentials_and_pass_errors_on(by_name):
    expect = {'LLM: Gemini': ('googlePalmApi', 'Gemini API'),
              'LLM: OpenAI': ('openAiApi', 'OpenAI API'),
              'LLM: OpenAI Image': ('openAiApi', 'OpenAI API')}
    for name, (ctype, cname) in expect.items():
        n = by_name[name]
        assert n['parameters']['nodeCredentialType'] == ctype
        assert n['credentials'][ctype]['name'] == cname
        # 失敗も LLM: Parse に渡し、使用量を書いてから止める。
        assert n['onError'] == 'continueRegularOutput'
    assert 'api.openai.com/v1/responses' in by_name['LLM: OpenAI']['parameters']['url']
    assert 'generativelanguage.googleapis.com' in by_name['LLM: Gemini']['parameters']['url']


def test_usage_is_written_once_per_article(wf, by_name):
    appends = [n for n in wf['nodes'] if n['type'] == 'n8n-nodes-base.googleSheets'
               and n['parameters'].get('sheetName', {}).get('value') == gw.USAGE_SHEET]
    assert [n['name'] for n in appends] == ['Usage: Write']
    cols = by_name['Usage: Write']['parameters']['columns']['value']
    assert set(cols) == set(gw.USAGE_COLUMNS)
    # 成功（Queue: Update の後）と失敗（Route の fail）の両方から通る。
    assert wf['connections']['Queue: Update']['main'] == [[gw.cn('Usage: Rows')]]
    assert dict(lean.ROUTES)['fail'] == 'Usage: Rows'


def test_one_draft_writer_for_both_paths(wf):
    writers = [n['name'] for n in wf['nodes'] if n['type'] == 'n8n-nodes-base.readWriteFile'
               and n['parameters'].get('operation') == 'write']
    assert writers == ['Draft: Write']


def test_image_folder_comes_from_config(by_name):
    folders = lean.load_image_folders()
    assert folders and all(re.match(r'^[A-Za-z0-9_-]+$', v) for v in folders.values())
    js = by_name['Map Variables']['parameters']['jsCode']
    for fid in folders.values():
        assert fid in js
    assert '$json.imgFolderId' in by_name['P6: List Reference Images']['parameters']['queryString']


def test_queue_row_is_found_by_claim_key(wf, by_name):
    """書き戻しは行番号ではなく、確保のときに書いた開始日時で行を探す。"""
    claim = by_name['Queue: Claim']['parameters']['columns']
    assert claim['value'][lean.CLAIM_KEY_COL] == '={{ $json.pipelineStartedAt }}'
    assert claim['value'][lean.RUN_ID_COL] == '={{ $execution.id }}'
    update = by_name['Queue: Update']['parameters']
    assert update['columns']['matchingColumns'] == [lean.CLAIM_KEY_COL]
    assert 'row_number' not in update['columns']['value']
    assert update['columns']['value'][lean.CLAIM_KEY_COL] == '={{ $json.claimKey }}'
    # RAW で書くので、日時の文字列が日付に変わらず、そのまま照合できる。
    assert by_name['Queue: Claim']['parameters']['options']['cellFormat'] == 'RAW'
    # 1 記事ごとにキューを読み直す（読んだ直後に確保する）。
    assert wf['connections']['Discord: Notify Success']['main'] == [[gw.cn('Queue: Read')]]
    assert 'Loop Over Items' not in by_name


def test_reference_images_skip_download_when_not_needed(wf, by_name):
    assert dict(lean.ROUTES)['refs'] == 'P6: References'
    assert wf['connections']['P6: List Reference Images']['main'] == [[gw.cn('P6: References')]]
    q = by_name['P6: List Reference Images']['parameters']['queryString']
    # フォルダーそのものも一覧に入れて、見えなくなったことと 0 枚を区別する。
    assert gw.IMG_FOLDER in q and '$json.imgFolder ' in q and '$json.imgFolderId' in q


def test_upload_target_is_checked_before_upload(by_name):
    _, prod = lean.prod_nodes()
    js = by_name['WP: Prepare Media']['parameters']['jsCode']
    assert gw.code_body(prod['WP: Validate Upload Target']['parameters']['jsCode']) in js
    assert js.index('f_WP__Validate_Upload_Target.call') < js.index('f_WP__Prepare_Media.call')


def test_removed_parts_are_gone(by_name):
    for gone in ('Queue: Reread', 'Queue: Final Recheck', 'Usage: Ensure Sheet',
                 'Queue: Result Read', 'Run: Check', 'P6: Find IMG Root', 'P6: Find Image Folder'):
        assert gone not in by_name


def test_written_json_matches_generator(wf):
    """組み方（ノードとつながり）だけを比べる。工程のコードの中身は比べない：本番の改修（#118 など）で
    この試験が落ちないようにする。中身は、本番から切り替える PR で生成し直して取り込む。"""
    with open(gw.os.path.join(gw.OUT, lean.FILENAME), encoding='utf-8') as f:
        written = json.load(f)
    pick = lambda w: [(n['name'], n['type']) for n in w['nodes']]
    assert pick(written) == pick(json.loads(json.dumps(wf)))
    assert written['connections'] == json.loads(json.dumps(wf['connections']))


def test_schedule_is_the_production_schedule(by_name):
    """予定の実行は、前の本番と同じ（毎日 06:00、有効）。"""
    _, prod = lean.prod_nodes()
    assert by_name['Daily Schedule'].get('disabled') is not True
    assert by_name['Daily Schedule']['parameters'] == prod['Daily Schedule']['parameters']


def test_deploy_accepts_it_as_production(wf):
    import sys
    sys.path.insert(0, str(gw.os.path.join(gw.BASE, 'tools', 'luna')))
    import deploy_shaman_google_sheets as d
    assert d.WORKFLOWS['production'] == (lean.FILENAME, lean.WORKFLOW_NAME)
    assert d.WORKFLOW_IDS['production'] == lean.WORKFLOW_ID
    assert set(d.WORKFLOWS) == {'test', 'production', 'apply'}
    sheets = {n['name'] for n in wf['nodes'] if n['type'] == 'n8n-nodes-base.googleSheets'}
    assert sheets == d.SHEET_NODES['production']
    env = {'SHAMAN_QUEUE_SPREADSHEET_ID': 'queue1', 'SHAMAN_QUEUE_TEST_SPREADSHEET_ID': 'test1',
           'SHAMAN_DRAFT_DIR': '/Users/n8n/drafts'}
    env.update({k: 'cred1' for k in d.EXPRESSION.findall(json.dumps(wf)) if d.CREDENTIAL_PLACEHOLDER.fullmatch(k)})
    payload = d.load_workflow(gw.os.path.join(gw.OUT, lean.FILENAME), 'production', env)
    assert all(n['parameters'].get('documentId', {}).get('value') == 'queue1'
               for n in payload['nodes'] if n['type'] == 'n8n-nodes-base.googleSheets')
    # 切り替えの前に実機試験に使った版は、公開を止める（削除しない）。
    assert d.RETIRED_WORKFLOWS['shaman_lean'] == 'SHAMAN Lean'


def test_claim_is_checked_against_a_fresh_read(wf, by_name):
    """確保の直前に読み直し（Queue: Recheck）、本番の Queue: Check Claim のコードで照合してから確保する。"""
    assert wf['connections']['Daily: Idle?']['main'][1] == [gw.cn('Queue: Recheck')]
    assert wf['connections']['Queue: Recheck']['main'] == [[gw.cn('Map Variables')]]
    assert wf['connections']['Map Variables']['main'] == [[gw.cn('Queue: Claim')]]
    assert by_name['Queue: Recheck']['parameters']['operation'] == 'read'
    _, prod = lean.prod_nodes()
    assert gw.code_body(prod['Queue: Check Claim']['parameters']['jsCode']) in by_name['Map Variables']['parameters']['jsCode']


def test_every_waiting_row_is_picked_like_production(by_name):
    """前の本番と同じく、待機中・画像エラーの行を全部拾う（行の指定は受け付けない）。"""
    js = by_name['Queue: Pick']['parameters']['jsCode']
    assert 'body.rows' not in js and '試験の対象の行' not in js
    _, prod = lean.prod_nodes()
    assert gw.code_body(prod['Filter Rows']['parameters']['jsCode']) in js  # 止まった行の再開（recover）も同じコード



def test_s02_external_entry_and_return(wf, by_name):
    trigger = by_name['R3: Input']
    assert trigger['type'] == 'n8n-nodes-base.executeWorkflowTrigger'
    assert trigger['parameters'] == {'inputSource': 'passthrough'}
    assert wf['connections']['R3: Input']['main'] == [[gw.cn('Sites: Read Registry')]]
    assert wf['connections']['Queue: Pick']['main'] == [[gw.cn('Route')]]
    assert dict(lean.ROUTES)['externalDone'] == 'Usage: Rows'
    assert dict(lean.ROUTES)['externalResult'] == 'Daily: Idle?'
    assert wf['connections']['Run: End']['main'] == [[gw.cn('Route')]]
    assert wf['connections']['Daily: Idle?']['main'][0] == []
    assert "route === 'externalResult'" in by_name['Daily: Idle?']['parameters']['conditions']['conditions'][0]['leftValue']
    assert len(wf['nodes']) == 40


def test_s03_reuses_wp_http_and_keeps_queue_separate(wf, by_name):
    post = by_name['WP: Create Post']
    assert post['parameters']['method'] == "={{ $json.r3Lookup === true ? \"GET\" : \"POST\" }}"
    assert post['parameters']['url'] == "={{ $json.wpUrl.replace(/\\/$/, '') + \"/wp-json/wp/v2/posts\" + ($json.r3Lookup === true ? \"/\" + $json.targetWpPostId : \"\") }}"
    assert post['parameters']['sendBody'] is True
    assert post['parameters']['jsonBody'] == "={{ $json.r3Lookup === true ? '{}' : $json.wpPostBody }}"
    assert post['onError'] == 'continueRegularOutput'
    assert post['credentials']['httpBasicAuth']['name'] == 'SHAMAN / WordPress / MultiSite'
    assert wf['connections']['WP: Create Post']['main'] == [[gw.cn('Article: Finish')]]
    assert wf['connections']['Article: Finish']['main'] == [[gw.cn('Route')]]
    assert dict(lean.ROUTES)['queueWrite'] == 'Queue: Update'
    assert dict(lean.ROUTES)['externalDone'] == 'Usage: Rows'
    assert dict(lean.ROUTES)['externalResult'] == 'Daily: Idle?'
    assert len(wf['nodes']) == 40


def test_draft_and_reference_code_share_one_node_without_body_changes(wf, by_name):
    _, prod = lean.prod_nodes()
    js = gw.code_body(by_name['P6: References']['parameters']['jsCode'])
    assert lean.draft_load_js(prod) in js
    assert lean.references_js() in js
    assert 'Draft: Load' not in by_name
    assert wf['connections']['Draft From File']['main'] == [[gw.cn('P6: References')]]
    assert wf['connections']['P6: References']['main'] == [[gw.cn('Route')]]
    assert len(wf['nodes']) == 40
