import type { BotFace, BotState } from '../src/view.ts';

const COLORS = ['#f2937a', '#f0b44c', '#8fbf6a', '#5fb7ae', '#74a9e8', '#b79ae0', '#e493b7', '#c9b18c'], INK = '#1c2230', GEAR = '#56627c';
/** Petals, and how deep they are. */
const SHAPES = [[0, 0], [4, -.07], [5, .07], [3, .08], [6, .05], [8, .045]] as const;

const arc = (x: number, up: boolean) => <path d={`M${x - 2.6} 20.4q2.6 ${up ? -3.4 : 3} 5.2 0`} fill="none" stroke={INK} strokeWidth="1.9" strokeLinecap="round"/>;
const eye = (e: number, x: number) => [<circle cx={x} cy="19" r="2.2" fill={INK}/>, <ellipse cx={x} cy="19" rx="1.8" ry="3.1" fill={INK}/>,
  <><circle cx={x} cy="19" r="3.7" fill="#fff"/><circle cx={x + .5} cy="19.4" r="1.9" fill={INK}/></>, arc(x, true)][e];
const WEAR = [null,
  <g fill="none" stroke={INK} strokeWidth="1.3"><circle cx="13.6" cy="19" r="4.9"/><circle cx="26.4" cy="19" r="4.9"/><path d="M18.5 18.4q1.5-1 3 0"/></g>,
  <><path d="M20 4.5q0-6 7-6 0 6-7 6z" fill="#5c9a4a"/><path d="M20 6V3" stroke="#5c9a4a" strokeWidth="1.6"/></>,
  <><path d="M4.4 20a15.6 15.6 0 0 1 31.2 0" fill="none" stroke={GEAR} strokeWidth="2.2"/><rect x="1.6" y="17.5" width="5" height="8.5" rx="2.4" fill={GEAR}/><rect x="33.4" y="17.5" width="5" height="8.5" rx="2.4" fill={GEAR}/></>,
  <path d="M21.5-1 16.8 5h4l-1.6 4.6L24.6 3h-4z" fill="#e08a1e"/>];

/** A Bot's face. Its state shows on it: a dot when it needs the person, moving eyes at work, closed ones when disabled. */
export function Face({ face: { c, s, e, w, r }, size, state = '', grey }: { face: BotFace; size: number; state?: BotState; /** Not in use yet: itself, only without colour. */ grey?: boolean }) {
  const [petals, depth] = SHAPES[s] ?? SHAPES[0], points = Array.from({ length: 73 }, (_, i) => {
    const t = i / 72 * Math.PI * 2, d = 17.4 * (1 + depth * Math.cos(petals * t + r));
    return `${(20 + d * Math.cos(t)).toFixed(2)} ${(20 + d * Math.sin(t)).toFixed(2)}`;
  });
  return <span className="bot-face" data-state={state} data-grey={grey || undefined} style={{ width: size, height: size, padding: size * .07, background: `color-mix(in srgb, ${COLORS[c]} 20%, #fff)` }}><svg viewBox="0 0 40 40" aria-hidden="true">
    <path d={`M${points.join('L')}Z`} fill={COLORS[c]}/>
    <g className="bot-look"><g className="bot-eyes" style={{ animationDelay: `-${(c * .7 + s).toFixed(1)}s` }}>{state === 'off' ? <>{arc(13.6, false)}{arc(26.4, false)}</> : <>{eye(e, 13.6)}{eye(e, 26.4)}</>}</g></g>{WEAR[w]}</svg></span>;
}
