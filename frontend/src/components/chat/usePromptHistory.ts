import { useCallback, useEffect, useRef } from "react";

export type PromptHistoryDirection = "previous" | "next";

export interface PromptHistoryState {
  index: number | null;
  draft: string;
}

export interface PromptHistoryStep {
  state: PromptHistoryState;
  value: string;
}

/** Keep chronological user prompts, dropping blanks and adjacent duplicates. */
export function normalizePromptHistory(items: string[]): string[] {
  const result: string[] = [];
  for (const raw of items) {
    const value = raw.trim();
    if (!value || result[result.length - 1] === value) continue;
    result.push(value);
  }
  return result.slice(-100);
}

export function stepPromptHistory(
  history: string[],
  current: string,
  direction: PromptHistoryDirection,
  state: PromptHistoryState
): PromptHistoryStep | null {
  if (history.length === 0) return null;
  if (direction === "previous") {
    const entering = state.index === null;
    const previousIndex = state.index ?? history.length;
    const index = entering
      ? history.length - 1
      : Math.max(0, Math.min(previousIndex - 1, history.length - 1));
    return {
      value: history[index],
      state: { index, draft: entering ? current : state.draft },
    };
  }
  if (state.index === null) return null;
  if (state.index < history.length - 1) {
    const index = state.index + 1;
    return { value: history[index], state: { ...state, index } };
  }
  return { value: state.draft, state: { index: null, draft: state.draft } };
}

function canRecall(
  textarea: HTMLTextAreaElement,
  direction: PromptHistoryDirection
): boolean {
  if (textarea.selectionStart !== textarea.selectionEnd) return false;
  if (!textarea.value.includes("\n")) return true;
  return direction === "previous"
    ? textarea.selectionStart === 0
    : textarea.selectionEnd === textarea.value.length;
}

export function usePromptHistory(
  items: string[],
  scopeKey: string | number | null,
  setInput: (value: string) => void
) {
  const normalized = normalizePromptHistory(items);
  const historyRef = useRef<string[]>(normalized);
  historyRef.current = normalized;
  const stateRef = useRef<PromptHistoryState>({ index: null, draft: "" });
  const historyVersion = `${normalized.length}:${normalized[normalized.length - 1] ?? ""}`;

  useEffect(() => {
    stateRef.current = { index: null, draft: "" };
  }, [scopeKey]);

  useEffect(() => {
    stateRef.current = { index: null, draft: "" };
  }, [historyVersion]);

  const leaveHistory = useCallback((value: string) => {
    stateRef.current = { index: null, draft: value };
  }, []);

  const onHistoryKeyDown = useCallback(
    (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
      if (
        event.nativeEvent.isComposing ||
        event.shiftKey ||
        event.altKey ||
        event.ctrlKey ||
        event.metaKey
      ) {
        return;
      }
      const direction =
        event.key === "ArrowUp"
          ? "previous"
          : event.key === "ArrowDown"
            ? "next"
            : null;
      if (!direction || !canRecall(event.currentTarget, direction)) return;
      const step = stepPromptHistory(
        historyRef.current,
        event.currentTarget.value,
        direction,
        stateRef.current
      );
      if (!step) return;
      event.preventDefault();
      stateRef.current = step.state;
      setInput(step.value);
      const target = event.currentTarget;
      window.requestAnimationFrame(() => {
        const end = step.value.length;
        target.setSelectionRange(end, end);
      });
    },
    [setInput]
  );

  return { leaveHistory, onHistoryKeyDown };
}
