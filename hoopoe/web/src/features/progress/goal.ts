import type { CriterionDto, GoalState, TodoDto } from '../../api/types.ts';

const STATE: Record<GoalState, string> = {
  aligning: '待起草', review: '待你确认', running: '进行中', needs_you: '受阻', acceptance: '待验收',
  complete: '已验收', paused: '已暂停', cancelled: '已取消',
};
export const goalStateText = (todo: TodoDto) => todo.goalState ? STATE[todo.goalState] ?? todo.goalState : '';

/** A command with its argument boundaries visible. */
export const commandText = (argv: string[]) => argv.map(a => /^[\w@%+=:,./-]+$/.test(a) ? a : JSON.stringify(a)).join(' ');

/** What only the user can do on this Goal now. A Goal whose acceptance the Chief asked for is answered on that Ask. */
export function goalForUser(todo: TodoDto): 'confirm' | 'accept' | null {
  if (todo.mode === 'paused' || todo.status === 'completed' || todo.status === 'cancelled') return null;
  return todo.goalDraft ? 'confirm' : todo.evidenceSeen ? 'accept' : null;
}

const RESULT = { passed: '通过', failed: '未通过', waived: '你已接受未满足' };
const METHOD = { command: '命令检查', review: '独立 Review', person: '你确认', workflow: 'Workflow' };
export function criterionText(c: CriterionDto): string {
  if (c.result === 'waived') return RESULT.waived;
  if (c.method === 'workflow') return `Workflow ${c.workflow?.version} · ${c.result ? RESULT[c.result] : '未收到终态回执'}`;
  if (!c.result) return `${METHOD[c.method]} · 当前提交还没有结果`;
  return `${METHOD[c.method]} · ${RESULT[c.result]}${c.candidate ? ` @${c.candidate.slice(0, 10)}` : ''}${c.why ? `（${c.why}）` : ''}`;
}
