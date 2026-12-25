"""Production P1 OpenAI forced web search. Deep Research template retained separately."""
import json
from prompts import P1_PROMPT

BUILD_JS = r'''async function buildOpenAISearch(data) {
  const template = __PROMPT__;
  const prompt = template.replace(/\$\{(KEYWORD|OPTION1)\}/g, (_, key) => String(data[key] || ''));
  const model = 'gpt-6.2-sol';
  const requestBody = JSON.stringify({model, input: prompt, tools: [{type: 'web_search'}],
    tool_choice: 'required', include: ['web_search_call.action.sources'], reasoning: {effort: 'medium'},
    max_output_tokens: 16000, max_tool_calls: 20, store: false});
  const started = Date.now();
  return [{ json: { ...data, llmStep: 'P1', route: 'openai', p1OpenAI: true, p1Attempt: 1,
    p1SearchStartedAt: started, apiRequestedAt: started, openaiModel: model, requestBody } }];
}'''
PARSE_JS = r'''function parseOpenAISearch(data, response) {
  const prior = data.usageRows || [];
  const failed = response.error || !response.status;
  const errorDetail = response.error ? String(response.error.message || response.error.code || response.error).substring(0, 300) : '';
  const id = response.id;
  const validId = typeof id === 'string' && /^resp_[A-Za-z0-9_-]+$/.test(id);
  // One synchronous paid POST; no automatic regeneration.
  const calls = Array.isArray(response.output) ? response.output.filter(x => x.type === 'web_search_call') : [];
  const searchCalls = calls.filter(x => x.status === 'completed' && x.action && x.action.type === 'search').length;
  const rows = prior.concat(usageRowsOf([{json: response}], 'P1', 'LLM: Build').map(r => {
    const u = response.usage || {};
    const row = r.json;
    row['モデル'] = response.model || data.openaiModel || 'gpt-6.2-sol';
    row['停止理由'] = response.status || row['停止理由'];
    if (u.input_tokens_details && typeof u.input_tokens_details.cached_tokens === 'number') row['キャッシュ読み込みトークン'] = u.input_tokens_details.cached_tokens;
    row['usage'] = JSON.stringify({ ...u, response_id: id || null, status: response.status || 'error',
      web_search_calls: searchCalls, web_search_tool_calls: calls.length, usage_available: !!response.usage, ...(errorDetail ? {error: errorDetail} : {}) });
    return row;
  }));
  try {
    if (failed || !validId || response.status !== 'completed') throw new Error('P1 OpenAI Web Search: ' + (response.status || 'API error') + ' / ' + (id || 'no response ID') + (errorDetail ? ' / ' + errorDetail : '') + ' (no automatic regeneration)');
    const sources = {checkedAt: new Date().toISOString(), queries: [], sources: [], supports: [], searchCalls};
    const seen = new Map();
    function add(url, title) {
      if (typeof url !== 'string' || !/^https?:\/\/[^/\s]+/i.test(url)) return null;
      const host = url.match(/^https?:\/\/([^/?#\s]+)/i)[1];
      if (/(^|\.)(site-a\.example|site-b\.example)$/i.test(host)) return null;
      if (!seen.has(url)) {
        const no = sources.sources.length + 1;
        seen.set(url, no);
        sources.sources.push({no, title: String(title || host), url});
      }
      return seen.get(url);
    }
    for (const c of calls) {
      if (c.status !== 'completed') continue;
      const a = c.action || {};
      const q = a.queries || a.query;
      if (Array.isArray(q)) sources.queries.push(...q.filter(x => typeof x === 'string'));
      else if (typeof q === 'string') sources.queries.push(q);
      for (const s of a.sources || []) if (s) add(s.url, s.title);
    }
    const blocks = response.output.filter(x => x.type === 'message' && x.role === 'assistant').flatMap(x => x.content || []).filter(x => x.type === 'output_text');
    let cited = 0;
    for (const b of blocks) for (const a of b.annotations || []) {
      if (a.type !== 'url_citation') continue;
      const no = seen.get(a.url);
      if (no) { cited++; sources.supports.push({sources: [no], startIndex: a.start_index, endIndex: a.end_index}); }
    }
    if (!searchCalls || !sources.sources.length || !cited) throw new Error('P1 OpenAI Web Search: search or citations missing (no automatic regeneration)');
    const researchText = blocks.map(b => b.text || '').join('\n').trim();
    const required = ['メインキーワードと検索意図', '関連キーワード', '記事に使える具体的な事実', '数値・製品仕様・固有名詞', '確認できなかった情報'];
    const headings = [...researchText.matchAll(/^##[ \t]+(.+?)[ \t]*$/gm)].map(m => m[1].trim());
    if (headings.length !== required.length || required.some((h, i) => h !== headings[i])) throw new Error('P1 OpenAI Web Search: five required headings missing or out of order');
    const gaps = researchText.split(/^##[ \t]+確認できなかった情報[ \t]*$/m)[1].trim();
    const hasGaps = gaps && !/^[\s*・-]*(なし|特になし|ありません)[。．.]?\s*$/.test(gaps);
    // Preserve original report and source URLs internally; pass only site names downstream.
    function withoutUrls(s) {
      return s.replace(/\[([^\]\n]+)\]\(\s*(?:https?:\/\/|www\.)[^\n)]*\)/gi, '$1')
        .replace(/(?:https?:\/\/|www\.)[^\s<>"'「」『』【】、。）（]+/gi, '');
    }
    const sourceNote = '\n\n## 情報源（確認日 ' + sources.checkedAt.substring(0,10) + '）\n' +
      sources.sources.map(s => '- [' + s.no + '] ' + (withoutUrls(s.title).trim() || s.url.match(/^https?:\/\/([^/?#\s]+)/i)[1])).join('\n');
    const knowledge = withoutUrls(researchText) + sourceNote;
    return [{json: {...data, p1Retry: false, p1Knowledge: knowledge,
      researchText, p1Sources: sources, p1ResearchStatus: hasGaps ? 'P1: 検索で確認できなかった情報があります（追加の調査が必要）' : null,
      p1ResearchGaps: hasGaps ? gaps : '', p1SourceFormat: 'OpenAI web_search_call.action.sources / url_citation',
      p1ElapsedMs: Date.now()-data.p1SearchStartedAt, usageRows: rows, route: 'build', llmStep: 'P2'}}];
  } catch (e) {
    return [{json: {...__fail(data, e).json, usageRows: rows}}];
  }
}'''


def build_js():
    prompt = P1_PROMPT.replace('Google検索', 'Web検索') + '\n記事のスタンス：${OPTION1}。提供された経験・見解と外部の事実を区別し、掲載サイト自身の記事を根拠に使わないこと。'
    return BUILD_JS.replace('__PROMPT__', json.dumps(prompt, ensure_ascii=False), 1)
