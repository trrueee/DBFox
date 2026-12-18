import { useCallback, useState } from "react";
import type { ApiConfig, LlmConfigDraft } from "../lib/api/types";
import { enrollCredential } from "../lib/api/credentials";
import {
  createLlmConfigDraft,
  discardLlmConfigDraft,
  getStoredApiConfig,
  saveStoredApiConfig,
} from "../lib/llmConfig";
import { useSavedApiConfig } from "./useSavedApiConfig";

export function useApiConfig() {
  const config = useSavedApiConfig();
  const [draft, setDraft] = useState<LlmConfigDraft>(() => createLlmConfigDraft(getStoredApiConfig()));
  const [open, setOpen] = useState(false);
  const [saved, setSaved] = useState(false);

  const updateDraft = useCallback((partial: Partial<LlmConfigDraft>) => {
    setDraft((previous) => ({ ...previous, ...partial }));
  }, []);

  const handleSave = useCallback(async () => {
    let credentialId = draft.credentialId.trim();
    const apiKey = draft.apiKey.trim();
    if (apiKey) {
      const reference = await enrollCredential("llm_api_key", apiKey);
      credentialId = reference.id;
    }
    const apiBase = draft.apiBase.trim();
    const pi = getStoredApiConfig().pi;
    const next: ApiConfig = {
      pi: pi?.map(account => ({ ...account, active: false })),
      credentialId,
      apiBase,
      modelName: draft.modelName.trim(),
      provider: draft.provider,
    };
    saveStoredApiConfig(next);
    setDraft(createLlmConfigDraft(next));
    setSaved(true);
    setTimeout(() => setSaved(false), 2000);
    setOpen(false);
  }, [draft]);

  const handleCancel = useCallback(() => {
    setDraft((currentDraft) => discardLlmConfigDraft(currentDraft, config));
    setOpen(false);
  }, [config]);

  return {
    config,
    draft,
    updateDraft,
    open,
    setOpen,
    saved,
    handleSave,
    handleCancel,
    isConfigured: Boolean(config.credentialId),
  } as const;
}
