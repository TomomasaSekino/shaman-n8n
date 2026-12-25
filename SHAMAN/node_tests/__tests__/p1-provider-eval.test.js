'use strict';
const { loadWorkflow, runCode } = require('../helpers/code-node');
const WF = loadWorkflow('SHAMAN_Prompt_Eval.json');
const j = json => ({json});
const headings = '## メインキーワードと検索意図\n意図\n## 関連キーワード\nk\n## 記事に使える具体的な事実\n事実\n## 数値・製品仕様・固有名詞\n数値\n## 確認できなかった情報\nなし';
const input = model => ({KEYWORD:'アジング ケミホタル 付け方',MODEL_PRO:model});
const build = async (provider,model) => (await runCode(WF,'Build P1 Request ['+provider+']',[j(input(model))]))[0];
const open = async (body,b) => (await runCode(WF,'Parse Research [gpt]',[j(body)],{'Build P1 Request [gpt]':[b]}))[0].json;
const deep = async (body,stamp) => (await runCode(WF,'Parse Research [deep-research]',[j(body)],{'Eval: Stamp':[j(stamp)]}))[0].json;
const completed = {id:'v1_abc',status:'completed',steps:[
  {type:'google_search_call',arguments:{queries:['k']}},
  {type:'model_output',content:[{type:'text',text:headings,annotations:[{type:'url_citation',url:'https://example.org/a',title:'source'}]}]}
]};
test('P1 OpenAI: same prompt, required search, URL deduplication, no citation-only fallback',async()=>{
  const b = await build('gpt','gpt-6.2-sol');
  const native=(await runCode(WF,'Build P1 Request',[j(input('gemini-3.1-pro-preview'))]))[0];
  expect(JSON.parse(b.json.requestBody)).toMatchObject({input:JSON.parse(native.json.requestBody).contents[0].parts[0].text,tool_choice:'required',tools:[{type:'web_search'}],include:['web_search_call.action.sources']});
  const msg={type:'message',role:'assistant',content:[{type:'output_text',text:headings,annotations:[{type:'url_citation',url:'https://example.org/b'}]}]};
  const out=await open({status:'completed',output:[{type:'web_search_call',status:'completed',action:{query:'k',sources:[{url:'https://example.org/a'},{url:'https://example.org/a'}]}},msg]},b);
  expect(out.researchText).toBe(headings);
  expect(out.p1Sources.sources).toHaveLength(1);
  expect(out.p1Sources.searchCalls).toBe(1);
  expect(out.p1Retry).toBe(false);
  await expect(open({status:'completed',output:[msg]},b)).rejects.toThrow('search sources missing');
  await expect(open({status:'incomplete',output:[msg]},b)).rejects.toThrow('not completed');
});
test('Deep Research: one POST, bounded GET polling, completed with citations',async()=>{
  const b=await build('deep-research','deep-research-preview-04-2026');
  expect(JSON.parse(b.json.requestBody)).toMatchObject({agent:'deep-research-preview-04-2026',background:true,store:true});
  expect(b.json.p1PollCount).toBe(0);
  const waiting=await deep({id:'v1_abc',status:'in_progress'},b.json);
  expect(waiting).toMatchObject({p1PollCount:1,p1InteractionId:'v1_abc',p1PollPending:true,requestBody:null});
  const out=await deep(completed,waiting);
  expect(out).toMatchObject({researchText:headings,p1PollPending:false,p1PollCount:1,p1InteractionId:'v1_abc',p1SourceFormat:'model_output.content.annotations.url_citation'});
  expect(out.p1Sources.sources).toHaveLength(1);
  expect(out.p1Sources.searchCalls).toBe(1);
  await expect(deep({id:'v1_abc',status:'in_progress'},{...waiting,p1PollCount:70})).rejects.toThrow('polling limit');
  await expect(deep({id:'different',status:'completed'},waiting)).rejects.toThrow('interaction ID');
  await expect(deep({id:'v1_abc',status:'failed'},waiting)).rejects.toThrow('terminal status');
  await expect(build('deep-research','deep-research-max-preview-04-2026')).rejects.toThrow('normal agent');
});
test('Deep Research: missing citations are explicitly unknown in evaluation',async()=>{
  const b=await build('deep-research','deep-research-preview-04-2026');
  const out=await deep({id:'v1_abc',status:'completed',steps:[{type:'model_output',content:[{type:'text',text:headings}]}]},b.json);
  expect(out.p1ResearchStatus).toContain('情報源の形式は未確認');
  expect(out.p1Sources.sources).toHaveLength(0);
  expect(out.p1Sources.searchCalls).toBeNull();
});
