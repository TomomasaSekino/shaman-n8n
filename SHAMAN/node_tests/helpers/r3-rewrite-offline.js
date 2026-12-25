'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { runCode } = require('./code-node');
const workflow = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const item = json => [{json}];

(async () => {
  const refs = {};
  let data = item({});
  for (const node of workflow.nodes.slice(1)) {
    data = await runCode(workflow, node.name, structuredClone(data), structuredClone(refs));
    refs[node.name] = data;
  }
  assert.equal(data[0].json.ok, true);
  assert.equal(data[0].json.apiCalls, 0);
  assert.ok(!/<a\b/i.test(data[0].json.articleHtml));
  for (const step of [2, 3, 4]) {
    const name = 'Build P' + step + ' Request';
    const buildIndex = workflow.nodes.findIndex(n => n.name === name);
    const upstream = refs[workflow.nodes[buildIndex-1].name][0].json;
    const request = JSON.parse(refs[name][0].json.requestBody);
    assert.ok(JSON.stringify(request).includes(upstream.rewritePlan));
    assert.equal(JSON.stringify(request).includes('originalHtml'), false);
    const normal = await runCode(workflow, name, item({...upstream,processType:'new',rewritePlan:'DO_NOT_SEND_PLAN'}), structuredClone(refs));
    assert.ok(!normal[0].json.requestBody.includes('DO_NOT_SEND_PLAN'));
    assert.ok(!normal[0].json.requestBody.includes('承認済み改修計画'));
    if (step === 4) {
      const prompt = request.contents[0].parts[0].text;
      assert.ok(prompt.indexOf(upstream.rewritePlan) < prompt.indexOf('### 以下記事本文 ###'));
      assert.ok(prompt.includes(upstream.rewritePlan + '\n\n### 以下記事本文 ###'));
    }
    await assert.rejects(runCode(workflow, name, item({...upstream,rewritePlan:''}), structuredClone(refs)), /R3_PLAN_REQUIRED/);
  }
  const badOutline = item({candidates:[{content:{parts:[{text:'## 章\n### 節'}]}}]});
  await assert.rejects(runCode(workflow,'Parse Outline',badOutline,structuredClone(refs)), /R3_NO_RETRY/);
  assert.ok(refs['Build P4 Request'][0].json.htmlContent.includes('<h3>'), 'P4 baseline must remain available');
  const shortHtml = item({candidates:[{content:{parts:[{text:'<h2>章</h2><h3>節</h3><p>短い</p>'}]},finishReason:'STOP'}]});
  await assert.rejects(runCode(workflow,'Parse Strengthened',shortHtml,structuredClone(refs)), /R3_NO_RETRY/);
  console.log('R3 offline chain and fail-closed checks: PASS');
})().catch(e => { console.error(e); process.exitCode = 1; });
