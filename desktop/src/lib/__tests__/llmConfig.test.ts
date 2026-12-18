import { beforeEach, describe, expect, it } from "vitest";

import {
  API_CONFIG_STORAGE_KEY,
  DEFAULT_API_CONFIG,
  buildConversationLlmPayload,
  buildLlmTestValues,
  createLlmConfigDraft,
  discardLlmConfigDraft,
  getStoredApiConfig,
  saveStoredApiConfig,
} from "../llmConfig";

describe("llmConfig credential boundary", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it("serializes only the opaque credential reference and LLM preferences", () => {
    saveStoredApiConfig({
      credentialId: "cred_llm_api_key_123",
      apiBase: " https://example.test/v1 ",
      modelName: " qwen-plus ",
    });

    const raw = localStorage.getItem(API_CONFIG_STORAGE_KEY);
    expect(raw).not.toContain("apiKey");
    expect(JSON.parse(raw ?? "{}")).toEqual({
      credentialId: "cred_llm_api_key_123",
      apiBase: "https://example.test/v1",
      modelName: "qwen-plus",
      provider: "openai-responses",
    });
  });

  it("uses Pi by explicit selection without forwarding compatibility endpoint settings", () => {
    saveStoredApiConfig({
      ...DEFAULT_API_CONFIG,
      credentialId: "legacy-reference",
      pi: [
        { provider: "openai", model: "other", credentialId: "inactive", active: false },
        { provider: "anthropic", model: "model-id", credentialId: "pi-reference", active: true },
      ],
    });
    const saved = getStoredApiConfig();
    expect(buildConversationLlmPayload(saved)).toEqual({
      pi_provider: "anthropic", model_name: "model-id", llm_credential_id: "pi-reference",
    });
    expect(createLlmConfigDraft(saved)).not.toHaveProperty("pi");
  });

  it("deletes a legacy localStorage value containing a plaintext API key", () => {
    localStorage.setItem(API_CONFIG_STORAGE_KEY, JSON.stringify({
      apiKey: "TEST_LLM_SECRET",
      apiBase: "https://example.test/v1",
      modelName: "qwen-plus",
    }));

    expect(getStoredApiConfig()).toEqual(DEFAULT_API_CONFIG);
    expect(localStorage.getItem(API_CONFIG_STORAGE_KEY)).toBeNull();
  });

  it("discarding a draft does not change the saved credential preference", () => {
    saveStoredApiConfig({
      credentialId: "cred_llm_api_key_saved",
      apiBase: "https://example.test/v1",
      modelName: "saved-model",
      provider: "openai-chat",
    });

    const saved = getStoredApiConfig();
    const discarded = discardLlmConfigDraft({
      apiKey: "TEST_LLM_SECRET",
      credentialId: "cred_llm_api_key_draft",
      apiBase: "https://other.test/v1",
      modelName: "draft-model",
    }, saved);

    expect(discarded).toEqual({
      apiKey: "",
      credentialId: "cred_llm_api_key_saved",
      apiBase: "https://example.test/v1",
      modelName: "saved-model",
      provider: "openai-chat",
    });
    expect(getStoredApiConfig()).toEqual(saved);
  });

  it("preserves an explicit protocol for a custom endpoint across probe and Run", () => {
    saveStoredApiConfig({
      credentialId: "cred_llm_api_key_saved",
      apiBase: "https://example.test/v1",
      modelName: "custom-model",
      provider: "openai-chat",
    });

    const saved = getStoredApiConfig();
    expect(buildLlmTestValues(saved).provider).toBe("openai-chat");
    expect(buildConversationLlmPayload(saved).provider).toBe("openai-chat");
  });
});
