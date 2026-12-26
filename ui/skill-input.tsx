import { Fragment, useEffect, useId, useImperativeHandle, useLayoutEffect, useRef, useState } from 'react';
import type { KeyboardEvent, Ref } from 'react';
import './skill-input.css';

type Skill = { name: string; description: string };
type SkillCatalog = { skills: Skill[]; prefix: '$' | '/' | '/skill:' };
type LoadSkills = (signal: AbortSignal) => Promise<SkillCatalog>;
type Range = { from: number; to: number };
type Search = Range & { kind: 'inline' | 'manual'; query: string; draft: string };
type Chip = Range & { kind: 'chip'; skill: Skill };

export type SkillInputHandle = { focus(): void; openSkills(): void };

type SkillInputProps = {
  value: string;
  onChange: (value: string) => void;
  loadSkills: LoadSkills;
  onSend: () => void;
  readOnly: boolean;
  label: string;
  placeholder: string;
  ref?: Ref<SkillInputHandle>;
};

function searchAt(text: string, from: number, to: number): Search | null {
  if (from !== to) return null;
  const before = text.slice(0, from);
  const inline = /(?:^|\s)\$([\p{L}\p{N}_][\p{L}\p{N}_.-]*)?$/u.exec(before);
  const slash = /^\/([^\s/]*)$/.exec(before);
  if (!inline && !slash) return null;
  const rest = text.slice(from);
  if (inline && !inline[1] && /^[^\p{L}\p{N}_\s]/u.test(rest)) return null;
  if (slash && /^[^\s]*\//.test(rest)) return null;
  const query = inline?.[1] ?? slash?.[1] ?? '';
  const suffix = (slash ? /^[^\s/]*/ : /^[\p{L}\p{N}_.-]*/u).exec(rest)![0];
  return { kind: 'inline', query: slash ? query.replace(/^skill:/, '') : query, from: from - query.length - 1, to: from + suffix.length, draft: text };
}

export function SkillInput({ value, onChange, loadSkills, onSend, readOnly, label, placeholder, ref }: SkillInputProps) {
  const editor = useRef<HTMLTextAreaElement>(null);
  const mirror = useRef<HTMLDivElement>(null);
  const queryInput = useRef<HTMLInputElement>(null);
  const caret = useRef<number | null>(null);
  const composing = useRef(false);
  const listId = useId();
  const [menu, setMenu] = useState<Search | Chip | null>(null);
  const [activeIndex, setActiveIndex] = useState(0);
  const [catalog, setCatalog] = useState<{ load: LoadSkills; result?: SkillCatalog }>();
  const currentCatalog = catalog?.load === loadSkills ? catalog : undefined;
  const search = !readOnly && menu && menu.kind !== 'chip' && menu.draft === value ? menu : null;
  const tokens = Array.from(value.matchAll(/(?:^|\s)(\$|\/skill:|\/)([a-z0-9_][a-z0-9_.-]*)(?=\s|$)/gi));
  const needsSkills = Boolean(search) || tokens.length > 0;

  useEffect(() => {
    if (!needsSkills || currentCatalog) return;
    const request = new AbortController();
    void loadSkills(request.signal).then(
      result => { if (!request.signal.aborted) setCatalog({ load: loadSkills, result }); },
      () => { if (!request.signal.aborted) setCatalog({ load: loadSkills }); },
    );
    return () => request.abort();
  }, [needsSkills, loadSkills, currentCatalog]);

  const prefix = currentCatalog?.result?.prefix;
  const skills = currentCatalog?.result?.skills ?? [];
  const names = new Map(skills.map(skill => [skill.name, skill]));
  const chips: Chip[] = [];
  for (const match of tokens) {
    const skill = names.get(match[2]!);
    if (!prefix || match[1] !== prefix || !skill) continue;
    const to = match.index + match[0].length;
    chips.push({ kind: 'chip', skill, from: to - skill.name.length - prefix.length, to });
  }
  const details = !readOnly && menu?.kind === 'chip'
    ? chips.find(chip => chip.from === menu.from && chip.to === menu.to && chip.skill.name === menu.skill.name)
    : undefined;
  const query = search?.query.toLowerCase();
  const options = query === undefined ? [] : skills.filter(skill =>
    skill.name.toLowerCase().includes(query) || skill.description.toLowerCase().includes(query),
  );
  const selectedIndex = Math.min(activeIndex, options.length - 1);
  const activeOption = selectedIndex >= 0 ? listId + '-' + selectedIndex : undefined;

  useImperativeHandle(ref, () => ({
    focus: () => editor.current?.focus(),
    openSkills() {
      const input = editor.current;
      if (!input || readOnly) return;
      setActiveIndex(0);
      setMenu({ kind: 'manual', from: input.selectionStart, to: input.selectionEnd, query: '', draft: value });
    },
  }));

  const isManual = search?.kind === 'manual';
  useLayoutEffect(() => {
    if (isManual) queryInput.current?.focus();
  }, [isManual]);
  useLayoutEffect(() => {
    if (caret.current !== null && editor.current) {
      const input = editor.current;
      input.focus();
      input.setSelectionRange(caret.current, caret.current);
      caret.current = null;
    }
    syncScroll();
  });
  useLayoutEffect(() => {
    if (activeOption) document.getElementById(activeOption)?.scrollIntoView?.({ block: 'nearest' });
  }, [activeOption]);

  function syncScroll() {
    if (editor.current && mirror.current) mirror.current.scrollTop = editor.current.scrollTop;
  }

  function updateMenu(input: HTMLTextAreaElement) {
    if (readOnly || composing.current || caret.current !== null) return;
    const next = searchAt(input.value, input.selectionStart, input.selectionEnd);
    const continuing = menu?.kind === 'inline' && menu.from === next?.from;
    if (next && (continuing || !chips.some(chip => chip.from === next.from && chip.to === next.to))) {
      if (menu?.kind === 'inline' && menu.from === next.from && menu.to === next.to && menu.query === next.query && menu.draft === next.draft) return;
      setActiveIndex(0);
      setMenu(next);
    } else {
      setMenu(previous => previous?.kind === 'inline' ? null : previous);
    }
  }

  function replace(range: Range, text: string, to = range.to) {
    caret.current = range.from + text.length;
    setMenu(null);
    onChange(value.slice(0, range.from) + text + value.slice(to));
  }

  function choose(skill: Skill) {
    if (!search || !prefix) return;
    const before = value.slice(0, search.from);
    const space = before && !/\s$/.test(before) ? ' ' : '';
    const to = value[search.to] === ' ' ? search.to + 1 : search.to;
    replace(search, space + prefix + skill.name + ' ', to);
  }

  function dismiss() {
    setMenu(null);
    if (isManual) editor.current?.focus();
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement | HTMLInputElement>) {
    if (readOnly || composing.current || event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === 'Escape' && menu) {
      event.preventDefault();
      event.stopPropagation();
      dismiss();
      return;
    }
    if (search && (event.key === 'ArrowDown' || event.key === 'ArrowUp') && options.length) {
      event.preventDefault();
      setActiveIndex((selectedIndex + (event.key === 'ArrowDown' ? 1 : -1) + options.length) % options.length);
      return;
    }
    if (event.key === 'Enter' && (isManual || !event.shiftKey)) {
      event.preventDefault();
      const skill = options[selectedIndex];
      if (skill) choose(skill);
      else if (!search) onSend();
      return;
    }
    if (event.currentTarget === editor.current && !event.altKey && !event.metaKey && !event.ctrlKey && !event.shiftKey) {
      const input = event.currentTarget;
      const { selectionStart, selectionEnd } = input;
      if (selectionStart === selectionEnd) {
        const chip = chips.find(chip => (event.key === 'Backspace' && chip.to === selectionStart) ||
          (event.key === 'Delete' && chip.from === selectionStart));
        if (chip) {
          event.preventDefault();
          replace(chip, '');
        }
      }
    }
  }

  return <div className="skill-input" onBlur={event => {
    if (!event.currentTarget.contains(event.relatedTarget)) setMenu(null);
  }}>
    <textarea ref={editor} className="skill-input-editor" rows={1} value={value} readOnly={readOnly}
      aria-label={label} placeholder={placeholder}
      aria-autocomplete="list"
      aria-controls={search && !isManual ? listId : undefined}
      aria-activedescendant={search && !isManual ? activeOption : undefined}
      onChange={event => {
        onChange(event.currentTarget.value);
        updateMenu(event.currentTarget);
      }}
      onSelect={event => updateMenu(event.currentTarget)}
      onClick={() => { if (details) dismiss(); }}
      onScroll={syncScroll} onKeyDown={onKeyDown}
      onCompositionStart={() => { composing.current = true; setMenu(null); }}
      onCompositionEnd={event => { composing.current = false; updateMenu(event.currentTarget); }} />
    <div ref={mirror} className="skill-input-mirror">
      {chips.map((chip, index) => <Fragment key={chip.from}>
        <span aria-hidden="true">{value.slice(chips[index - 1]?.to ?? 0, chip.from)}</span>
        <mark className="skill-input-chip" data-skill-name={chip.skill.name} role="button" tabIndex={readOnly ? undefined : 0}
          aria-hidden={readOnly || undefined} aria-label={'Skill ' + chip.skill.name} aria-expanded={details?.from === chip.from}
          onClick={() => { if (!readOnly) setMenu(details?.from === chip.from ? null : chip); }}
          onKeyDown={event => {
            if (event.key === 'Enter' || event.key === ' ') {
              event.preventDefault();
              setMenu(details?.from === chip.from ? null : chip);
            } else if (event.key === 'Escape') {
              dismiss();
            }
          }}>{value.slice(chip.from, chip.to)}</mark>
      </Fragment>)}
      <span aria-hidden="true">{value.slice(chips.at(-1)?.to ?? 0) + '\n'}</span>
    </div>
    {search && <div className="skill-input-menu">
      {isManual && <input ref={queryInput} type="search" aria-label="搜索 Skill" placeholder="搜索 Skill" aria-autocomplete="list"
        value={search.query} aria-controls={listId} aria-activedescendant={activeOption}
        onChange={event => { setActiveIndex(0); setMenu({ ...search, query: event.currentTarget.value }); }}
        onKeyDown={onKeyDown} />}
      <div id={listId} role="listbox" aria-label="选择 Skill" className="skill-input-options">
        {options.map((skill, index) => <button key={skill.name} id={listId + '-' + index} type="button"
          role="option" tabIndex={-1} aria-selected={index === selectedIndex}
          onPointerDown={event => event.preventDefault()} onClick={() => choose(skill)}>
          <strong>{skill.name}</strong>{skill.description && <span>{skill.description}</span>}
        </button>)}
      </div>
      {!options.length && (currentCatalog && !currentCatalog.result
        ? <button type="button" className="skill-input-retry" onClick={() => {
          setCatalog(undefined);
          (isManual ? queryInput.current : editor.current)?.focus();
        }}>加载失败，重试</button>
        : <div role="status">{currentCatalog ? '没有匹配的 Skill' : '正在加载 Skill…'}</div>)}
    </div>}
    {details && <div className="skill-input-menu skill-input-details">
      <strong>{details.skill.name}</strong>
      {details.skill.description && <span>{details.skill.description}</span>}
      <button type="button" aria-label={'移除 Skill ' + details.skill.name} onClick={() => replace(details, '')}>移除</button>
    </div>}
  </div>;
}
