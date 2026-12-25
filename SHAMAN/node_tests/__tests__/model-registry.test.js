'use strict';
const { runNode } = require('../helpers/n8n-mock');

// Map Variables embeds model names from the registry in generate_workflows.py (no $env at run time).
// Build nodes read data.MODEL_* with a literal fallback.

const ROW = { siteConfig: {}, siteId: 'S1', rowIndex: 3 };

describe('Model Registry — Map Variables 集約', () => {
  test('env未設定時はリテラルにフォールバックする', async () => {
    const out = await runNode('Map Variables', [ROW]);
    expect(out[0].MODEL_PRO).toBe('gemini-3.1-pro-preview');
    expect(out[0].MODEL_FLASH_LITE).toBe('gemini-3.1-flash-lite');
    expect(out[0].MODEL_IMAGE).toBe('gemini-3.1-flash-image-preview');
    expect(out[0].MODEL_P3).toBe('gpt-6.2-sol');
    expect(out[0].MODEL_CLAUDE).toBe('gemini-4-neon');
  });

  test('$env を読まない（n8n 2.x は拒否する）。モデルは生成時に埋め込む', async () => {
    const out = await runNode('Map Variables', [ROW], { env: { GEMINI_MODEL_PRO: 'ignored' } });
    expect(out[0].MODEL_PRO).toBe('gemini-3.1-pro-preview');
    expect(out[0].MODEL_P3).toBe('gpt-6.2-sol');
    expect(out[0].MODEL_CLAUDE).toBe('gemini-4-neon');
    expect(out[0].IMAGE_PROVIDER).toBe('openai');
    expect(out[0].IMAGE_QUALITY).toBe('medium');
    expect(out[0].imgFolder).toBe('S1');
  });
});

describe('Model Registry — Build ノードが data.MODEL_* を参照', () => {
  test('Build P1 Request: data.MODEL_PRO を使う', async () => {
    const out = await runNode('Build P1 Request', [{ KEYWORD: 'k', MODEL_PRO: 'custom-pro' }]);
    expect(out[0].geminiModel).toBe('custom-pro');
  });

  test('Build P1 Request: MODEL_PRO 未指定ならリテラルfallback', async () => {
    const out = await runNode('Build P1 Request', [{ KEYWORD: 'k' }]);
    expect(out[0].geminiModel).toBe('gemini-3.1-pro-preview');
  });

  test('Build P3 Request: P1設定とは別のMODEL_P3でOpenAI Responsesを呼ぶ', async () => {
    const out = await runNode('Build P3 Request', [{
      KEYWORD: 'k', outlineText: '<h2>test</h2>', p1Knowledge: 'source',
      MODEL_PRO: 'gemini-3.1-pro-preview', MODEL_P3: 'gpt-6.2-sol',
    }]);
    const req = JSON.parse(out[0].requestBody);
    expect(req.model).toBe('gpt-6.2-sol');
    expect(req.store).toBe(false);
    expect(req.reasoning.effort).toBe('medium');
    expect(out[0].openaiModel).toBe('gpt-6.2-sol');
  });

  test('Build P4 Request: MODEL_CLAUDE にNeonを設定しGemini形式で呼ぶ', async () => {
    const out = await runNode('Build P4 Request', [{
      htmlContent: '<h2>test</h2>', p1Knowledge: 'source', MODEL_CLAUDE: 'gemini-4-neon',
    }]);
    expect(out[0].geminiModel).toBe('gemini-4-neon');
    const req = JSON.parse(out[0].requestBody);
    expect(req.contents[0].parts[0].text).toContain('test');
    expect(req.generationConfig.maxOutputTokens).toBe(65536);
  });
});
