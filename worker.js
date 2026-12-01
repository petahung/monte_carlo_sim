const MODELS = [
  {
    id: 'openai/gpt-oss-120b', // Groq 官方推薦取代 llama-3.3-70b-versatile（Production, 1K RPD）
    params: { reasoning_effort: 'low', include_reasoning: false, max_completion_tokens: 4096 },
  },
  {
    id: 'openai/gpt-oss-20b',  // Groq 官方推薦取代 llama-3.1-8b-instant（Production, 1K RPD）
    params: { reasoning_effort: 'low', include_reasoning: false, max_completion_tokens: 4096 },
  },
  {
    id: 'qwen/qwen3.8-27b',    // 備援（Preview, 1K RPD，繁中佳）
    params: { reasoning_effort: 'none', max_completion_tokens: 2048 },
  },
];

export default {
  async fetch(request, env) {
    const corsHeaders = {
      'Access-Control-Allow-Origin': '*',
      'Access-Control-Allow-Methods': 'POST, OPTIONS',
      'Access-Control-Allow-Headers': 'Content-Type',
    };

    if (request.method === 'OPTIONS') return new Response(null, { headers: corsHeaders });
    if (request.method !== 'POST') return new Response('Method Not Allowed', { status: 405 });

    let prompt;
    try { ({ prompt } = await request.json()); }
    catch { return new Response('Bad Request', { status: 400 }); }
    if (!prompt || prompt.length > 4000) return new Response('Bad Request', { status: 400 });

    let lastStatus = 429;
    let lastError = 'All models quota exceeded. Please retry tomorrow.';

    for (const { id: model, params } of MODELS) {
      let res;
      try {
        res = await fetch('https://api.groq.com/openai/v1/chat/completions', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'Authorization': `Bearer ${env.GROQ_KEY}`,
          },
          body: JSON.stringify({
            model,
            messages: [
              {
                role: 'system',
                content: '你是量化交易投資人。直接輸出最終文章正文，嚴禁輸出規劃步驟、草稿標記、輸入資料整理、需求說明、自我評估、核查清單或任何形式的免責聲明。',
              },
              { role: 'user', content: prompt },
            ],
            temperature: 0.7,
            ...params,
          }),
        });
      } catch (err) {
        lastStatus = 502;
        lastError = err.message || 'Upstream fetch failed';
        continue;
      }

      let data;
      try {
        data = await res.json();
      } catch {
        lastStatus = res.status >= 500 ? 502 : res.status;
        lastError = `Invalid JSON response (HTTP ${res.status})`;
        if (res.status >= 500 || res.status === 429) continue;
        return new Response(JSON.stringify({ error: lastError }), {
          status: 502,
          headers: { ...corsHeaders, 'Content-Type': 'application/json' },
        });
      }

      const errCode = data?.error?.code;
      const shouldFallback =
        res.status === 429 ||
        res.status >= 500 ||
        res.status === 404 ||
        errCode === 'model_not_found' ||
        errCode === 'model_decommissioned';

      if (shouldFallback) {
        lastStatus = res.status === 429 ? 429 : 502;
        lastError = data;
        continue;
      }

      if (!res.ok) {
        return new Response(JSON.stringify({ error: data }), {
          status: 502,
          headers: { ...corsHeaders, 'Content-Type': 'application/json' },
        });
      }

      const rawText = data?.choices?.[0]?.message?.content ?? '';
      const text = rawText.replace(/<think>[\s\S]*?<\/think>\s*/g, '').trim();
      const finishReason = data?.choices?.[0]?.finish_reason ?? 'unknown';
      return new Response(JSON.stringify({ text, finishReason, model }), {
        headers: { ...corsHeaders, 'Content-Type': 'application/json' },
      });
    }

    return new Response(JSON.stringify({ error: lastError }), {
      status: lastStatus,
      headers: { ...corsHeaders, 'Content-Type': 'application/json' },
    });
  },
};
