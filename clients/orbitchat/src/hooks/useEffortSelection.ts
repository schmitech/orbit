import { useMemo, useState } from 'react';
import type { AllowedModel } from '../types';

export interface EffortSelection {
  /** Levels the selected model accepts; empty when effort can't be chosen. */
  levels: string[];
  /** Chosen level, or undefined to use the model's configured default. */
  effort: string | undefined;
  setEffort: (effort: string | undefined) => void;
}

/**
 * Thinking-effort choice for the selected model. Picking another model, or loading
 * another agent's models, resets it to the default.
 */
export function useEffortSelection(models: AllowedModel[], modelName: string | null): EffortSelection {
  const model = models.find(candidate => candidate.name === modelName);
  const [previousModel, setPreviousModel] = useState(model);
  const [effort, setEffort] = useState<string | undefined>(undefined);
  if (model !== previousModel) {
    setPreviousModel(model);
    setEffort(undefined);
  }

  return useMemo(() => ({ levels: model?.allowed_efforts ?? [], effort, setEffort }), [model, effort]);
}
