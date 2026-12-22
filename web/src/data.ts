import {useEffect, useState} from 'react';

export type Status = 'broken' | 'warning' | 'flaky' | 'safe' | 'pinned' | 'skipped';
export type Blame = {kind: string; file: string; symbol: string; line: number; reason: string; confidence: string};
export type Failure = {id: string; message: string; text: string; blame: Blame | null};
export type Project = {
  name: string; repo: string; downloads: number; status: Status; reason: string; detail: string; commit: string;
  passed: number; seconds: number; failures: Failure[]; flaky: string[]; unconfirmed: number; notes: string[];
};
export type RunSummary = {
  id: string; package: string; baseline: string; candidate: string; started: number; updated: number;
  state: 'running' | 'finished' | 'stopped'; counts: Partial<Record<Status, number>>;
};
export type Run = Omit<RunSummary, 'counts'> & {
  python: string; as_of: string | null; seconds?: number; active: Record<string, string>; results: Project[];
};

type Dot = 'success' | 'warning' | 'error' | 'neutral';
export const STATUS: Record<Status, {label: string; dot: Dot}> = {
  broken: {label: 'Breaks', dot: 'error'},
  warning: {label: 'New deprecation warnings', dot: 'warning'},
  flaky: {label: 'Unclear', dot: 'warning'},
  safe: {label: 'No breakage found', dot: 'success'},
  pinned: {label: 'Not affected', dot: 'neutral'},
  skipped: {label: 'Could not test', dot: 'neutral'},
};
export const ORDER = Object.keys(STATUS) as Status[];

const SILENT_FOR = 30 * 60; // seconds; a run this quiet was closed without saying so
export const isRunning = (run: Pick<Run, 'state' | 'updated'>) =>
  run.state === 'running' && Date.now() / 1000 - run.updated < SILENT_FOR;

export const plural = (n: number, word: string) => `${n.toLocaleString()} ${word}${n === 1 ? '' : 's'}`;

export const capitalize = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

export function groupFailures(failures: Failure[]): Failure[][] {
  const groups = new Map<string, Failure[]>();
  for (const f of failures) {
    const key = f.blame ? `${f.blame.file} ${f.blame.symbol}` : f.message.split('\n')[0];
    groups.set(key, [...(groups.get(key) ?? []), f]);
  }
  return [...groups.values()].sort((a, b) => b.length - a.length);
}

/** Load JSON and keep it fresh, so a running check updates by itself. */
export function usePolled<T>(url: string | null, every: number) {
  const [state, setState] = useState<{url: string | null; data?: T; error?: string}>({url: null});
  useEffect(() => {
    if (!url) return;
    let stopped = false;
    const load = async () => {
      try {
        const response = await fetch(url);
        if (!response.ok) throw new Error(response.status === 404 ? 'This run no longer exists.' : `The server answered ${response.status}.`);
        const data = (await response.json()) as T;
        if (!stopped) setState({url, data});
      } catch (e) {
        const error = e instanceof TypeError ? 'Ripple’s dashboard is not running. Start it again with “ripple dashboard”.' : (e as Error).message;
        if (!stopped) setState(old => ({url, data: old.url === url ? old.data : undefined, error}));
      }
    };
    load();
    const timer = setInterval(load, every);
    return () => {
      stopped = true;
      clearInterval(timer);
    };
  }, [url, every]);
  return state.url === url ? state : {url};
}
