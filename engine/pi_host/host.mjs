// One SDK session per admitted run. Python owns the lease and durable tool state.
// No disk transcript, ambient config, workspace tools, credentials or child agents.
import { createHash } from "node:crypto";
import { createInterface } from "node:readline";
import { prepareSkill, redactSkillPaths } from "./curated_skills.mjs";

const input = createInterface({ input: process.stdin });
const lines = input[Symbol.asyncIterator]();
const fail = () => process.exit(2);
input.once("close", fail);
process.on("uncaughtException", fail);
process.on("unhandledRejection", fail);
process.stdout.on("error", fail);
const send = value => process.stdout.write(JSON.stringify(value) + "\n");
async function receive() {
  try {
    const { value, done } = await lines.next();
    if (done) fail();
    return JSON.parse(value);
  } catch {
    fail();
  }
}

const cfg = await receive();
const endpoint = new URL(cfg.url);
if (endpoint.protocol !== "http:" || endpoint.hostname !== "127.0.0.1" ||
    !endpoint.port || endpoint.pathname !== "/v1" || endpoint.username || endpoint.password ||
    endpoint.search || endpoint.hash) fail();

// Only the pinned managed local Responses endpoint. Even implicit provider
// retries must have a fresh, durable Turn; there is no HTTP redirect fallback.
const fetch = globalThis.fetch;
let allowed = false;
globalThis.fetch = (resource, init) => {
  const url = resource instanceof Request ? resource.url : String(resource);
  if (!allowed || url !== cfg.url + "/responses" ||
      (init?.method ?? resource?.method) !== "POST") fail();
  allowed = false;
  return fetch(resource, { ...init, redirect: "error" });
};

const { createAgentSession, ModelRuntime, SessionManager, DefaultResourceLoader, SettingsManager } =
  await import("@earendil-works/pi-coding-agent");
const cwd = process.cwd();
const skill = prepareSkill(cfg.prompt, cfg.workspace, cwd);
const modelRuntime = await ModelRuntime.create({
  refreshOnCreate: false, allowModelNetwork: false, authPath: cwd + "/auth.json", modelsPath: null,
});
const provider = "dbfox-local";
const api = "openai-responses";
const cost = { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 };
modelRuntime.registerProvider(provider, {
  api, baseUrl: cfg.url, apiKey: "ollama",
  models: [{ id: cfg.model, name: cfg.model, reasoning: false, input: ["text"],
    cost, contextWindow: cfg.context, maxTokens: cfg.tokens }],
});
const settings = SettingsManager.inMemory({
  enableAnalytics: false, retry: { enabled: false, maxRetries: 0, provider: { maxRetries: 0 } },
  compaction: { enabled: false }, cacheWarming: "off", transport: "sse",
});
const manager = SessionManager.inMemory();
for (const pair of cfg.history) {
  manager.appendMessage({ role: "user", content: [{ type: "text", text: pair.question }], timestamp: Date.now() });
  manager.appendMessage({
    role: "assistant", content: [{ type: "text", text: pair.answer }], api, provider, model: cfg.model,
    usage: { ...cost, totalTokens: 0, cost: { ...cost, total: 0 } }, stopReason: "stop", timestamp: Date.now(),
  });
}
const loader = new DefaultResourceLoader({
  cwd, agentDir: cwd, settingsManager: settings, noExtensions: true, noSkills: true,
  additionalSkillPaths: skill ? [skill.file] : [],
  skillsOverride: ({ skills, diagnostics }) => ({
    skills: skill ? skills.filter(s => s.name === skill.name && s.filePath === skill.file) : [],
    diagnostics,
  }),
  noPromptTemplates: true, noThemes: true, noContextFiles: true, disabledBuiltinExtensions: ["mcp"],
  systemPrompt: cfg.system,
  extensionFactories: [pi => {
    pi.on("before_provider_request", async ({ payload }) => {
      try {
        const request = {
          ...payload,
          input: payload.input.map(item => {
            if (["system", "developer"].includes(item.role)) return { ...item, content: cfg.system };
            if (!skill || item.role !== "user") return item;
            const redact = text => redactSkillPaths(text, skill);
            const content = Array.isArray(item.content)
              ? item.content.map(block => typeof block.text === "string" ? { ...block, text: redact(block.text) } : block)
              : redact(item.content);
            return { ...item, content };
          }),
          store: false, think: false, max_output_tokens: cfg.tokens,
          parallel_tool_calls: cfg.workspace === true, tools: cfg.tools,
        };
        const body = JSON.stringify(request);
        send({ type: "request", hash: createHash("sha256").update(body).digest("hex"),
          bytes: Buffer.byteLength(body) });
        if (!(await receive()).admitted) fail();
        allowed = true;
        return request;
      } catch {
        // Throwing alone would let Pi continue after an extension error.
        fail();
      }
    });
    pi.on("message_update", ({ assistantMessageEvent: e }) => {
      if (["text_start", "text_delta", "text_end"].includes(e.type)) {
        send({ type: e.type, index: e.contentIndex, delta: e.delta });
      }
    });
    pi.on("message_end", ({ message }) => {
      if (message.role !== "assistant") return;
      const calls = message.content.filter(part => part.type === "toolCall")
        .map(({ id, name, arguments: args }) => ({ id, name, arguments: args }));
      send({ type: "turn", calls, reason: message.stopReason, usage: message.usage });
    });
  }],
});
await loader.reload();
if (skill && (loader.getSkills().skills.length !== 1 || loader.getSkills().diagnostics.length)) fail();
const names = cfg.tools.map(t => t.name);
const { session } = await createAgentSession({
  cwd, agentDir: cwd, modelRuntime, model: modelRuntime.getModel(provider, cfg.model),
  resourceLoader: loader, settingsManager: settings, sessionManager: manager,
  tools: names,
  customTools: cfg.tools.map(tool => ({
    name: tool.name, label: tool.name, description: tool.description, parameters: tool.parameters,
    // Pi's v1.10.0 executes the entire batch sequentially if any member uses
    // this mode. Each turn and dispatch remains in the product lease.
    executionMode: "sequential",
    async execute(id, args) {
      send({ type: "invoke", id, name: tool.name, args });
      const reply = await receive();
      if (reply.id !== id || typeof reply.output !== "string") fail();
      return { content: [{ type: "text", text: reply.output }], details: {}, terminate: reply.terminal };
    },
  })),
});
if (session.getActiveToolNames().sort().join(",") !== names.sort().join(",")) fail();
try {
  await session.prompt(cfg.prompt, { expandPromptTemplates: Boolean(skill) });
  await new Promise(resolve => process.stdout.write('{"type":"finished"}\n', resolve));
} finally {
  session.dispose();
  input.off("close", fail);
  input.close();
  process.stdin.destroy();
}
