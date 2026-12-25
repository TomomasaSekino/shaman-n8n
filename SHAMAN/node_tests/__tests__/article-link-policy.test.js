'use strict';
const { runNode } = require('../helpers/n8n-mock');
const data = {
  siteId:'example.org',targetWpPostId:1954,
  arbwArticles:[1,2,3,4,1954].map(i=>({site_id:'example.org',wp_post_id:i,title:'Article '+i,url:'https://example.org/'+i})).concat([{site_id:'other.org',wp_post_id:6,title:'Other',url:'https://other.org/6'}]),
  p1Sources:{sources:[{title:'Official source',url:'https://official.org/report'}]},
  p1Knowledge:'## 記事に使える具体的な事実\nhttps://invented.org/x\n## 情報源\n- 公式資料 https://public.org/report\n## 確認できなかった情報\nhttps://not-source.org/x'
};
test('final post enforces exact source and article allowlists, caps and preserves text',async()=>{
  const html='<h2>Test</h2>'+[1,2,3,4,1954].map(i=>'<a href="https://example.org/'+i+'">I'+i+'</a>').join('')+
    '<a href="https://other.org/6">other</a><a href="https://official.org/report">source</a><a href="https://public.org/report">second</a><a href="https://invented.org/x">invented</a><a href="https://not-source.org/x">unknown</a>';
  const [out]=await runNode('Build WP Post',[{...data,articleHtml:html}]);
  const result=JSON.parse(out.wpPostBody).content;
  expect(result).toContain('<a href="https://example.org/1">I1</a>');
  expect(result).toContain('I4I1954other');
  expect(result).toContain('<a href="https://official.org/report">source</a>secondinventedunknown');
  expect(out.articleStats).toMatchObject({internalLinks:3,externalLinks:1,linksRemoved:6});
});
test('untrusted href and duplicate href attributes are removed',async()=>{
  const [out]=await runNode('Build WP Post',[{...data,articleHtml:'<h2>Test</h2><a href="https://example.org/1" href="https://bad.org/">bad</a><a href="javascript:alert(1)">evil</a>'}]);
  expect(JSON.parse(out.wpPostBody).content).toBe('<h2>Test</h2>badevil');
  expect(out.articleStats.linksRemoved).toBe(2);
});
