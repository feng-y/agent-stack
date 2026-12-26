// Only format simple, single-line lists. Mixed Markdown must keep its original structure.
export function acceptanceText(question: string, basis: string) {
  const goal = /^(请验收目标(?:（有 \d+ 条未通过）)?)：([\s\S]+)$/.exec(question);
  if (!goal || !basis.startsWith('Chief 说明：\n')) return;
  const evidence = basis.slice('Chief 说明：\n'.length);
  const lines = evidence.split('\n');
  const simple = lines.every(line => /^- (?:结论\s*\d+\s*[（(]|风险|阻塞|未通过|遗留|注意|限制|待确认|待处理)/.test(line)
    && !/```|~~~/.test(line));
  const items = simple ? lines.map(line => {
    const match = /^- 结论\s*\d+\s*[（(]([^）)]+)[）)]\s*[：:]\s*(.+)$/.exec(line);
    return match ? { title: match[1]!, text: match[2]! } : { title: '', text: line.slice(2) };
  }) : [];
  return { title: goal[1]!, goal: goal[2]!, evidence, items };
}

// Match only command records from acceptance.describe. Keep warnings and unknown formats verbatim.
export function checkSummary(item: string) {
  const match = /^([^「]+「[^」]+」)：命令 (.+) (未通过|通过) @[0-9a-f]{12} 于 [^，\n]+(，.*)?$/.exec(item);
  if (!match || /(?:未通过|通过) @/.test(match[2]!)) return item;
  return match[1] + '：' + match[3] + (match[4] ?? '');
}
