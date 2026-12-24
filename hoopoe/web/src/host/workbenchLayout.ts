// CSS pixels. Keep the conversation usable before spending space on either side.
export const WORKBENCH_CENTER_MIN = 560;
export const WORKBENCH_DRAWER_QUERY = '(max-width: 1075px)'; // the least the rail and three columns need is 60 + 220 + 560 + 236

export const WORKBENCH_PANELS = {
  navigation: { min: 220, max: 400, initial: 264 },
  details: { min: 236, max: 500, initial: 344 },
} as const;
export type WorkbenchPanel = keyof typeof WORKBENCH_PANELS;
export type PanelWidths = Record<WorkbenchPanel, number>;
type OpenPanels = Record<WorkbenchPanel, boolean>;
type WidthPreferences = PanelWidths & { priority: WorkbenchPanel };

export const otherPanel = (panel: WorkbenchPanel): WorkbenchPanel =>
  panel === 'navigation' ? 'details' : 'navigation';

export function clampPanelWidth(panel: WorkbenchPanel, width: number, max: number = WORKBENCH_PANELS[panel].max) {
  const { min } = WORKBENCH_PANELS[panel];
  return Math.max(min, Math.min(Math.round(width), Math.floor(max)));
}

export function readWidthPreferences(raw: string | null): WidthPreferences {
  let value: Record<string, unknown> | null = null;
  try {
    const parsed: unknown = JSON.parse(raw ?? 'null');
    if (parsed && typeof parsed === 'object') value = parsed as Record<string, unknown>;
  } catch { /* tolerate older/invalid browser preferences */ }
  const width = (panel: WorkbenchPanel) => {
    const saved = value?.[panel];
    return typeof saved === 'number' && Number.isFinite(saved)
      ? clampPanelWidth(panel, saved) : WORKBENCH_PANELS[panel].initial;
  };
  return { navigation: width('navigation'), details: width('details'),
    priority: value?.priority === 'navigation' ? 'navigation' : 'details' };
}

export function panelWidthLimit(panel: WorkbenchPanel, contentWidth: number, oppositeWidth: number) {
  const { min, max } = WORKBENCH_PANELS[panel];
  return Math.max(min, Math.min(max, Math.floor(contentWidth) - oppositeWidth - WORKBENCH_CENTER_MIN));
}

export function fitWorkbenchWidths(preferences: WidthPreferences, contentWidth: number, open: OpenPanels): PanelWidths {
  const first = preferences.priority;
  const second = otherPanel(first);
  const next: PanelWidths = { navigation: 0, details: 0 };
  if (open[first]) {
    next[first] = clampPanelWidth(first, preferences[first],
      panelWidthLimit(first, contentWidth, open[second] ? WORKBENCH_PANELS[second].min : 0));
  }
  if (open[second]) {
    next[second] = clampPanelWidth(second, preferences[second], panelWidthLimit(second, contentWidth, next[first]));
  }
  return next;
}
