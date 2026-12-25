"""Prompt templates for the SEO blog workflow generator (public edition).

The prompt bodies are not published. Each constant keeps only the ${...}
placeholders that the generated workflow fills in at run time.
"""

INTENT_PROMPT = '（公開版では、このプロンプトの本文を省略しています）\n{keyword}'

RESEARCH_PROMPT = '（公開版では、このプロンプトの本文を省略しています）\n{keyword}\n{plan}'

AUDIT_PROMPT = '（公開版では、このプロンプトの本文を省略しています）\n{keyword}\n{plan}\n{research}\n{sources}'

FOLLOWUP_PROMPT = '（公開版では、このプロンプトの本文を省略しています）\n{keyword}\n{research}\n{audit}'

SYNTHESIS_PROMPT = '（公開版では、このプロンプトの本文を省略しています）\n{keyword}\n{plan}\n{research}\n{audit}\n{followup}'
