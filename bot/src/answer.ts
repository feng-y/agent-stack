import { containsMemorySecret } from '@superagent/core';

type Fact = { text: string; everyone: boolean; against: string };
type Answer = { message: string; remember: Fact[]; value: Record<string, unknown> };

function parseAnswer(text: string): { text: string; answer: Answer } {
  let value: any;
  try { value = JSON.parse(text.replace(/^\s*```(?:json)?\s*|\s*```\s*$/g, '')); } catch { /* words */ }
  const message = value?.message;
  const facts: Fact[] = [];
  if (value && typeof value === 'object' && 'remember' in value && !Array.isArray(value.remember)) {
    delete value.remember;
    text = JSON.stringify(value);
  }
  if (Array.isArray(value?.remember)) {
    const kept = value.remember.filter((entry: any) => {
      const fact = typeof entry === 'string' ? entry : entry?.text;
      const against = typeof entry?.against === 'string' ? entry.against.trim() : '';
      if (typeof fact !== 'string' || !fact.trim() || containsMemorySecret(fact) || containsMemorySecret(against)) return false;
      if (typeof entry !== 'string' && Object.keys(entry).some(key => !['text', 'everyone', 'against'].includes(key))) return false;
      facts.push({ text: fact, everyone: entry?.everyone === true, against });
      return true;
    });
    if (kept.length !== value.remember.length) {
      value.remember = kept;
      text = JSON.stringify(value);
    }
  }
  const answer = typeof message === 'string' && (message.trim() || value.look || value.quiet || value.ask || value.change || value.task)
    ? { message, remember: facts.slice(0, 3), value }
    : { message: text, remember: [], value: {} };
  return { text, answer };
}

/** The agreed JSON. Anything else is only words: it changes and remembers nothing. */
export function readAnswer(text: string): Answer {
  return parseAnswer(text).answer;
}

export function cleanAnswer(text: string): string {
  return parseAnswer(text).text;
}
