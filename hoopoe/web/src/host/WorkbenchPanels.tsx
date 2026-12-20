import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import {
  clampPanelWidth, fitWorkbenchWidths, otherPanel, panelWidthLimit, readWidthPreferences,
  WORKBENCH_PANELS, WORKBENCH_WIDTH_KEY, type WorkbenchPanel,
} from './workbenchLayout.ts';

type Drag = { panel: WorkbenchPanel; pointer: number; startX: number; startWidth: number; opposite: number; element: HTMLDivElement };
const PANEL_NAMES = {
  navigation: { label: '项目导航宽度', controls: 'peer-workspace-sidebar' },
  details: { label: '任务详情宽度', controls: 'peer-task-context' },
} as const;

export function WorkbenchPanels({ narrow, navigation, details, onFold, children }: {
  narrow: boolean; navigation: boolean; details: boolean; onFold: (panel: WorkbenchPanel) => void; children: ReactNode;
}) {
  const body = useRef<HTMLDivElement>(null);
  const drag = useRef<Drag | null>(null);
  const [contentWidth, setContentWidth] = useState(() => window.innerWidth);
  const [preferences, setPreferences] = useState(() => {
    try { return readWidthPreferences(localStorage.getItem(WORKBENCH_WIDTH_KEY)); }
    catch { return readWidthPreferences(null); }
  });
  const [preview, setPreview] = useState<{ panel: WorkbenchPanel; width: number } | null>(null);
  const open = { navigation, details };

  useLayoutEffect(() => {
    const element = body.current;
    if (!element) return;
    const measure = () => setContentWidth(element.clientWidth);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  function cancel() {
    const current = drag.current;
    drag.current = null;
    if (current?.element.hasPointerCapture(current.pointer)) current.element.releasePointerCapture(current.pointer);
    setPreview(null);
  }

  useEffect(() => {
    if (drag.current && (narrow || (drag.current.panel === 'navigation' ? !navigation : !details))) cancel();
  }, [narrow, navigation, details]);

  function save(panel: WorkbenchPanel, width: number) {
    const next = { ...preferences, [panel]: width, priority: panel };
    setPreferences(next);
    try { localStorage.setItem(WORKBENCH_WIDTH_KEY, JSON.stringify(next)); } catch { /* optional storage */ }
  }

  // Fit directly from the preferences, never saving temporary viewport constraints.
  const widths = fitWorkbenchWidths(preferences, contentWidth, open);
  if (preview && drag.current && !narrow && open[preview.panel]) {
    const opposite = otherPanel(preview.panel);
    widths[opposite] = open[opposite] ? Math.min(drag.current.opposite, panelWidthLimit(opposite, contentWidth,
      WORKBENCH_PANELS[preview.panel].min)) : 0;
    widths[preview.panel] = clampPanelWidth(preview.panel, preview.width,
      panelWidthLimit(preview.panel, contentWidth, widths[opposite]));
  }

  function pointerWidth(current: Drag, clientX: number) {
    const delta = (clientX - current.startX) * (current.panel === 'navigation' ? 1 : -1);
    return clampPanelWidth(current.panel, current.startWidth + delta,
      panelWidthLimit(current.panel, contentWidth, widths[otherPanel(current.panel)]));
  }

  return <div ref={body} className="peer-body" data-narrow={narrow || undefined} data-resizing={preview?.panel}
    data-fold-catalog={!navigation || undefined} data-fold-context={!details || undefined}
    style={{ '--peer-navigation-width': widths.navigation+'px', '--peer-details-width': widths.details+'px' } as CSSProperties}>
    {children}
    {!narrow && (['navigation', 'details'] as const).filter(panel => open[panel]).map(panel => {
      const {label, controls} = PANEL_NAMES[panel];
      const {min, initial} = WORKBENCH_PANELS[panel];
      const current = widths[panel];
      const max = panelWidthLimit(panel, contentWidth, widths[otherPanel(panel)]);
      return <div key={panel} role="separator" tabIndex={0} aria-label={label} aria-orientation="vertical"
        aria-controls={controls} aria-valuemin={min} aria-valuemax={max} aria-valuenow={current}
        aria-valuetext={current+' 像素'}
        title={label+'：拖动或用方向键调整，双击恢复默认'}
        className="peer-panel-splitter" data-panel={panel}
        onDoubleClick={() => save(panel, initial)}
        onPointerDown={event => {
          if (event.button !== 0 || !event.isPrimary || drag.current) return;
          const element = event.currentTarget;
          element.focus();
          element.setPointerCapture(event.pointerId);
          drag.current = {panel, pointer: event.pointerId, startX: event.clientX, startWidth: current,
            opposite: widths[otherPanel(panel)], element};
          event.preventDefault();
        }}
        onPointerMove={event => {
          const active = drag.current;
          if (!active || active.pointer !== event.pointerId || active.panel !== panel) return;
          if (!preview && Math.abs(event.clientX - active.startX) < 2) return;
          setPreview({panel, width: pointerWidth(active, event.clientX)});
        }}
        onPointerUp={event => {
          const active = drag.current;
          if (!active || active.pointer !== event.pointerId || active.panel !== panel) return;
          const next = pointerWidth(active, event.clientX);
          if (Math.abs(event.clientX - active.startX) >= 2 && next !== active.startWidth) save(panel, next);
          cancel();
        }}
        onPointerCancel={cancel}
        onLostPointerCapture={event => { if (drag.current?.pointer === event.pointerId) cancel(); }}
        onKeyDown={event => {
          if (event.key === 'Escape' && drag.current) { event.preventDefault(); event.stopPropagation(); cancel(); return; }
          if (drag.current) return;
          let next: number;
          const sign = panel === 'navigation' ? 1 : -1;
          const step = event.shiftKey ? 40 : 10;
          switch (event.key) {
            case 'ArrowLeft': next = current - step * sign; break;
            case 'ArrowRight': next = current + step * sign; break;
            case 'Home': next = min; break;
            case 'End': next = max; break;
            case 'Enter': event.preventDefault(); onFold(panel); return;
            default: return;
          }
          event.preventDefault();
          next = clampPanelWidth(panel, next, max);
          if (next !== current) save(panel, next);
        }}>
        <span aria-hidden="true"/>
      </div>;
    })}
  </div>;
}
