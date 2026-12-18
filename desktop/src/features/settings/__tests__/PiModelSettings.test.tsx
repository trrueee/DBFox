import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { PiModelSettings } from "../PiModelSettings";
import { buildConversationLlmPayload, getStoredApiConfig } from "../../../lib/llmConfig";
import { piLogin } from "../../../lib/api/pi";

vi.mock("../../../lib/api/pi", () => ({
  piCatalog: async () => ({
    models: ["first", "second"].map(provider => ({ provider, name: provider, id: "model" })),
    oauth: ["first"], api_key: ["second"],
  }),
  piLogin: {
    start: vi.fn(), read: vi.fn(), answer: vi.fn(), logout: vi.fn(),
  },
}));

afterEach(() => { cleanup(); localStorage.clear(); });

it("accepts browser completion during a manual prompt and keeps references separate across providers", async () => {
  vi.mocked(piLogin.start)
    .mockResolvedValueOnce({ login_id: "1", status: "prompt", message: "Manual code" })
    .mockResolvedValueOnce({ login_id: "2", status: "done", credential_id: "second-ref" });
  vi.mocked(piLogin.read).mockResolvedValueOnce({ login_id: "1", status: "done", credential_id: "first-ref" });
  render(<QueryClientProvider client={new QueryClient()}><PiModelSettings showToast={vi.fn()} /></QueryClientProvider>);
  fireEvent.click(screen.getByText("选择模型"));
  const provider = await screen.findByLabelText("Pi 提供方");
  const model = screen.getByLabelText("Pi 模型");
  fireEvent.change(provider, { target: { value: "first" } });
  fireEvent.change(model, { target: { value: "model" } });
  fireEvent.click(screen.getByText("OAuth 登录"));
  await screen.findByText("Manual code");
  await screen.findByText("当前使用 first / model", {}, { timeout: 4000 });
  expect(piLogin.answer).not.toHaveBeenCalled();
  fireEvent.change(provider, { target: { value: "second" } });
  fireEvent.change(model, { target: { value: "model" } });
  fireEvent.change(screen.getByLabelText("Pi API Key"), { target: { value: "test-value" } });
  fireEvent.click(screen.getByText("使用 API Key"));
  await screen.findByText("当前使用 second / model");
  expect(JSON.stringify(localStorage)).not.toContain("test-value");
  fireEvent.change(provider, { target: { value: "first" } });
  fireEvent.click(screen.getByText("使用此模型"));
  expect(buildConversationLlmPayload(getStoredApiConfig()).llm_credential_id).toBe("first-ref");
  expect(piLogin.logout).not.toHaveBeenCalled();
});
