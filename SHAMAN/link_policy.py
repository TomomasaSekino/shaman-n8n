"""Shared link allowlist for article generation and final draft creation."""
LINK_POLICY_JS = r"""
function linkCandidates(data, external) {
  const site = String(data.siteId || '').toLowerCase();
  const target = String(data.targetWpPostId || '');
  function host(url) {
    const m = /^https?:\/\/([a-z0-9.-]+)(?=\/|[?#]|$)/i.exec(url);
    return m && !/[\s<>"'\\\x00-\x1f\x7f]/.test(url) ? m[1].toLowerCase() : '';
  }
  const inside = [], outside = [], seen = new Set();
  function add(list,title,url,internal) {
    if(typeof url !== 'string' || typeof title !== 'string' || !title.trim()) return;
    const h = host(url);
    if(!h || !site || (internal ? h !== site : h === site || h === 'vertexaisearch.cloud.google.com')) return;
    if(seen.has(url)) return;
    seen.add(url); list.push({title:title.trim(),url});
  }
  for(const a of (Array.isArray(data.arbwArticles) ? data.arbwArticles : [])) {
    if(a && a.site_id === site && String(a.wp_post_id) !== target) add(inside,a.title,a.url,true);
  }
  if(external) {
    for(const a of (Array.isArray(data.p1Sources && data.p1Sources.sources) ? data.p1Sources.sources : [])) {
      if(a) add(outside,String(a.title || a.url || ''),a.url,false);
    }
    let inSources = false;
    for(const line of String(data.p1Knowledge || '').split(/\r?\n/)) {
      if(/^##\s/.test(line)) inSources = /^##\s+情報源(?:\s|（|[(]|$)/.test(line);
      if(!inSources) continue;
      const urls = line.match(/https?:\/\/[^\s<>"'）)、。】]+/g) || [];
      for(const url of urls) add(outside,line.replace(url,'').trim() || url,url,false);
    }
  }
  return {internal:inside, external:outside};
}
function filterArticleLinks(html,data,external) {
  const c = linkCandidates(data,external);
  const inside = new Set(c.internal.map(x=>x.url)), outside = new Set(c.external.map(x=>x.url));
  let keptInternal=0,keptExternal=0,removed=0;
  const stack=[];
  const tags = /<!--[\s\S]*?-->|<\/?[a-zA-Z][\w:-]*(?=[\s/>])(?:[^"'<>]|"[^"]*"|'[^']*')*>/g;
  const result=String(html||'').replace(tags,tag=>{
    if(/^<\/a\s*>$/i.test(tag)) return stack.pop() ? '</a>' : '';
    if(!/^<a(?=[\s/>])/i.test(tag)) return tag;
    const attrs=tag.slice(2,-1);
    const hrefs=[];
    const pattern=/\s+([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>]+)))?/g;
    let m;
    while((m=pattern.exec(attrs))) if(m[1].toLowerCase()==='href') hrefs.push((m[2]??m[3]??m[4]??'').replace(/&amp;/g,'&'));
    const href=hrefs.length===1?hrefs[0]:'';
    const allowed=stack.length===0 && ((inside.has(href)&&keptInternal<3)||(outside.has(href)&&keptExternal<1));
    stack.push(allowed);
    if(!allowed){removed++;return '';}
    if(inside.has(href)) keptInternal++; else keptExternal++;
    return '<a href="'+href.replace(/&/g,'&amp;')+'">';
  });
  // Do not allow malformed or unterminated anchor markup to reach WordPress.
  if(stack.length || /<a(?=[\s/>])(?!(?: href="[^"]*">))/i.test(result)) throw Error('Malformed anchor markup');
  return {html:result,internal:keptInternal,external:keptExternal,removed};
}
function articleStats(html,links) {
  const plain=html.replace(/<[^>]+>/g,'').replace(/&nbsp;|\s/g,'');
  return {characters:Array.from(plain).length,h2:(html.match(/<h2(?=[\s>])/gi)||[]).length,
    h3:(html.match(/<h3(?=[\s>])/gi)||[]).length,h4:(html.match(/<h4(?=[\s>])/gi)||[]).length,
    images:(html.match(/<img(?=[\s>])/gi)||[]).length,internalLinks:links.internal,externalLinks:links.external};
}
"""
