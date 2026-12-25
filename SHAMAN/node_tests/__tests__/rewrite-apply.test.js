'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const wf = JSON.parse(fs.readFileSync(path.join(__dirname,'../../workflows/SHAMAN_Rewrite_Apply.json'),'utf8'));
const requestId = '12345678-1234-4234-8234-123456789abc';
const req = {requestId,siteId:'site-a.example',targetWpPostId:1954,draftPostId:3456};
const registry = [{SITE_ID:'site-a.example'}];
const draft = {id:3456,type:'post',status:'draft',title:{raw:'【リライト】元記事ID 1954 新タイトル'},
  content:{raw:'<p>新本文</p>'},meta:{st_description:'新説明',other:'not copied'},featured_media:17,categories:[9,2]};
const target = {id:1954,type:'post',status:'publish',slug:'unchanged',link:'https://site-a.example/unchanged/',
  title:{raw:'旧タイトル'},content:{raw:'<p>旧本文</p>'},meta:{st_description:'旧説明'},featured_media:10,categories:[1]};
const updated = {...target,title:{raw:'新タイトル'},content:draft.content,meta:{st_description:'新説明'},featured_media:17,categories:[2,9]};
const response = (body,statusCode=200) => ({body,statusCode});
async function run(name, input, refs={}) {
  const code = wf.nodes.find(n=>n.name===name).parameters.jsCode;
  const items=input.map(json=>({json}));
  const $=name=>({all:()=>refs[name].map(json=>({json})),first:()=>({json:refs[name][0]})});
  const ctx=vm.createContext({$,$input:{all:()=>items,first:()=>items[0]},$execution:{id:'777'}});
  const out=await new vm.Script('(async()=>{'+code+'})()').runInContext(ctx);
  return JSON.parse(JSON.stringify(out[0].json));
}
const entry=(request=req,siteRows=registry)=>run('Apply: Validate',siteRows,{'R3: Apply Input':[request]});
const advance=(d,res)=>run('Apply: Advance',[res],{'Apply: Done?':[d]});
const finish=d=>run('Apply: Result',[d]);
async function untilUpdate() {
  let d=await entry();
  for(const body of [draft,target,draft,target]) d=await advance(d,response(body));
  return d;
}
async function untilTrash() {
  let d=await untilUpdate();
  for(const body of [updated,updated,draft]) d=await advance(d,response(body));
  return d;
}
test('S04 success: only allowed fields, preserve target identity, read back then trash draft',async()=>{
  let d=await untilUpdate();
  expect(d).toMatchObject({stage:'update',updateAttempted:true,updated:false,trashed:false});
  expect(JSON.parse(d.wpBody)).toEqual({title:'新タイトル',content:'<p>新本文</p>',meta:{st_description:'新説明'},featured_media:17,categories:[2,9]});
  d=await advance(d,response(updated)); expect(d.stage).toBe('verifyTarget');
  d=await advance(d,response(updated)); expect(d).toMatchObject({stage:'verifyDraft',updated:true});
  d=await advance(d,response(draft)); expect(d.stage).toBe('trash');
  d=await advance(d,response({...draft,status:'trash'}));
  expect(await finish(d)).toMatchObject({ok:true,requestId,executionId:'777',targetWpPostId:1954,draftPostId:3456,stage:'applied',updated:true,trashed:true,needsReview:false,targetLink:target.link});
});
test.each([{requestId:'bad'},{targetWpPostId:3456},{draftPostId:0},{siteId:'https://evil.example'},{siteId:'unregistered.example'}])('invalid input stops before HTTP: %p',async change=>{
  const d=await entry({...req,...change});expect(d.done).toBe(true);expect((await finish(d)).ok).toBe(false);
});
test('caller cannot override target URL, stage or body',async()=>{
  expect(await entry({...req,wpUrl:'https://evil.example',stage:'trash',wpBody:'bad',updated:true})).toMatchObject({wpUrl:'https://site-a.example',stage:'readDraft',updated:false});
});
test.each([{status:'publish'},{status:'trash'},{id:1954},{type:'page'},{title:{raw:'【リライト】元記事ID 19540 新タイトル'}},{title:{rendered:'missing raw'}},{meta:{}},{content:{raw:''}},{categories:['2']}])('invalid draft stops before target write: %p',async change=>{
  const d=await advance(await entry(),response({...draft,...change}));expect(d).toMatchObject({done:true,error:'R3_INVALID_DRAFT_OR_MARKER',updateAttempted:false});
});
test.each([{status:'draft'},{id:999},{type:'page'},{link:'https://other.example/post'}])('invalid target: %p',async change=>{
  const d=await advance(await advance(await entry(),response(draft)),response({...target,...change}));expect(d).toMatchObject({done:true,error:'R3_INVALID_PUBLISHED_TARGET'});
});
test('already applied or ambiguous retry does not write or trash',async()=>{
  const d=await advance(await advance(await entry(),response(draft)),response(updated));expect(d).toMatchObject({done:true,needsReview:true,error:'R3_TARGET_ALREADY_MATCHES_DRAFT'});
});
test('draft edit and target edit before update stop',async()=>{
  let d=await advance(await advance(await entry(),response(draft)),response(target));
  expect(await advance(d,response({...draft,content:{raw:'changed'}}))).toMatchObject({done:true,error:'R3_DRAFT_CHANGED_BEFORE_UPDATE'});
  d=await advance(d,response(draft));
  expect(await advance(d,response({...target,content:{raw:'changed'}}))).toMatchObject({done:true,error:'R3_TARGET_CHANGED_BEFORE_UPDATE'});
});
test.each([{error:{message:'timeout'}},response({code:'rest_cannot_edit'},403),response({...updated,status:'draft'}),response({...updated,slug:'changed'})])('update failure never trashes: %p',async res=>{
  const d=await advance(await untilUpdate(),res);expect(await finish(d)).toMatchObject({ok:false,updated:false,trashed:false,updateAttempted:true,needsReview:true});
});
test('readback mismatch never trashes',async()=>{
  const d=await advance(await untilUpdate(),response(updated));const bad=await advance(d,response(target));
  expect(bad).toMatchObject({done:true,error:'R3_UPDATE_READBACK_MISMATCH',needsReview:true,trashed:false});
});
test('draft edited after confirmed update is retained',async()=>{
  let d=await advance(await untilUpdate(),response(updated));d=await advance(d,response(updated));
  const bad=await advance(d,response({...draft,title:{raw:'edited'}}));
  expect(await finish(bad)).toMatchObject({ok:false,updated:true,trashed:false,needsReview:true,error:'R3_DRAFT_CHANGED_AFTER_UPDATE'});
});
test.each([{error:'timeout'},response({code:'rest_cannot_delete'},403),response({...draft,status:'draft'})])('trash failure preserves partial outcome: %p',async res=>{
  const d=await advance(await untilTrash(),res);expect(await finish(d)).toMatchObject({ok:false,updated:true,trashed:false,needsReview:true,stage:'trash'});
});
test('missing registry and HTTP error stop safely',async()=>{
  expect(await entry(req,[{error:'timeout'}])).toMatchObject({done:true,error:'R3_REGISTRY_READ_FAILED'});
  expect(await advance(await entry(),response({code:'rest_post_invalid_id'},404))).toMatchObject({done:true,updateAttempted:false});
});
