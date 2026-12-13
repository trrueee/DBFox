// Verification-only Pi host. DBFox owns every tool execution and the final evidence check.
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";

const lines = createInterface({ input: process.stdin })[Symbol.asyncIterator]();
async function receive() {
  const line = await lines.next();
  if (line.done) throw new Error("Evaluator disconnected");
  return JSON.parse(line.value);
}
const send = (data) => process.stdout.write(JSON.stringify(data) + "\n");
const cfg = await receive();
const { createAgentSession, ModelRuntime, SessionManager, DefaultResourceLoader, SettingsManager } =
  await import(pathToFileURL(process.argv[2]).href);
const cwd = process.cwd();
const agentDir = cwd;
const modelRuntime = await ModelRuntime.create({
  refreshOnCreate: false, allowModelNetwork: false, authPath: cwd + "/auth.json", modelsPath: null,
});
modelRuntime.registerProvider("dbfox-local", {
  api: "openai-responses", baseUrl: cfg.url, apiKey: "ollama",
  models: [{ id: cfg.model, name: cfg.model, reasoning: false, input: ["text"],
    cost: {input: 0, output: 0, cacheRead: 0, cacheWrite: 0},
    contextWindow: cfg.context, maxTokens: cfg.tokens }],
});

let outputs = new Map();
const loader = new DefaultResourceLoader({
  cwd, agentDir, noExtensions: true, noSkills: true, noPromptTemplates: true, noThemes: true,
  systemPrompt: cfg.system,
  extensionFactories: [pi => {
    pi.on("before_provider_request", e => ({
      ...e.payload,
      input: e.payload.input.map(item => ["system","developer"].includes(item.role) ?
        {...item, content:cfg.system} : item),
      think: false, max_output_tokens: cfg.tokens, tools: cfg.tools,
    }));
    pi.on("message_end", async ({message}) => {
      if (message.role !== "assistant") return;
      if (message.stopReason === "error" || message.stopReason === "aborted") {
        send({failure: message.stopReason});
        return;
      }
      send({message});
      const reply = await receive();
      cfg.system = reply.system;
      cfg.tools = reply.tools;
      if (reply.feedback && !message.content.some(part => part.type === 'toolCall')) {
        await session.followUp(reply.feedback);
      }
      outputs = new Map(Object.entries(reply.outputs));
    });
  }],
});
await loader.reload();
const {session} = await createAgentSession({
  cwd, agentDir, modelRuntime, model: modelRuntime.getModel("dbfox-local", cfg.model),
  resourceLoader: loader, sessionManager: SessionManager.inMemory(),
  settingsManager: SettingsManager.inMemory({retry:{enabled:false}}),
  tools: cfg.tools.map(t => t.name),
  customTools: cfg.tools.map(t => ({
    name:t.name, label:t.name, description:t.description, parameters:t.parameters,
    async execute(id) {
      if (!outputs.has(id)) throw new Error("Missing DBFox observation");
      return {content:[{type:"text",text:outputs.get(id)}],details:{}};
    },
  })),
});
try {
  await session.prompt(cfg.prompt);
  send({finished:true});
} finally {
  session.dispose();
  process.stdin.destroy();
}
