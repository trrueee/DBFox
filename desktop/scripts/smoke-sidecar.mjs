import { randomBytes } from "node:crypto";
import { existsSync } from "node:fs";
import { copyFile, mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { isAbsolute, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { spawn, spawnSync } from "node:child_process";
import net from "node:net";

const rendererOrigin = "dbfox-app://localhost";
const targetTriplet = platformTargetTriplet();
const sidecarName = `dbfox-engine${process.platform === "win32" ? ".exe" : ""}`;
const sidecarPath = fileURLToPath(
  new URL(`../electron-resources/sidecar/${sidecarName}`, import.meta.url),
);
const repositoryRoot = fileURLToPath(new URL("../../", import.meta.url));

if (!existsSync(sidecarPath)) {
  throw new Error(`Packaged sidecar not found: ${sidecarPath}`);
}

// Keep the smoke runtime beneath the checked-out repository. On macOS,
// os.tmpdir() commonly returns a lexical /var/... path, while /var is a
// symlink to /private/var. The production runtime deliberately rejects any
// symlinked ancestor before destructive legacy cleanup, so using os.tmpdir()
// tested an impossible production path and made the frozen smoke fail before
// health. The checkout is a normal, private directory on every CI runner and
// exercises the same no-link runtime-root contract as the installed app.
const runtimeDir = await mkdtemp(join(process.cwd(), ".dbfox-sidecar-smoke-"));
const sourceDatabase = process.env.DBFOX_SMOKE_SOURCE_DATABASE;
if (sourceDatabase) {
  if (!existsSync(sourceDatabase)) {
    throw new Error(`Smoke-test source database not found: ${sourceDatabase}`);
  }
  const dataDir = join(runtimeDir, "data");
  await mkdir(dataDir, { recursive: true });
  await copyFile(sourceDatabase, join(dataDir, "dbfox_local.db"));
}
const smokeSourcePath = join(runtimeDir, "smoke-source.sqlite");
// The workspace must not overlap the private profile or its credentials.
const workspacePath = await mkdtemp(join(process.cwd(), ".dbfox-workspace-smoke-"));
await writeFile(join(workspacePath, "notes.txt"), "Frozen workspace smoke", "utf8");
createSmokeSourceDatabase(smokeSourcePath);
verifyFrozenWorkerEntrypoint();
const port = await reservePort();
let token = randomBytes(32).toString("hex");
let stderr = "";
let stdout = "";
let child = launchSidecar(token);

try {
  await Promise.race([
    waitUntilHealthy(child, port, token, () => stderr),
    new Promise((_, reject) => child.once("error", reject)),
  ]);
  assertControlProtocol(stdout, port);
  for (const path of ["/", "/api/v1/health", "/api/v1/conversations", "/api/v1/dlcs"]) {
    await expectRejectedToken(path);
    await expectRejectedToken(path, "wrong-token");
  }

  await apiJson("/api/v1/projects");
  await apiJson("/api/v1/conversations");
  const catalog = await apiJson("/api/v1/pi/catalog");
  if (!catalog.models?.length || !catalog.api_key?.length || !catalog.oauth?.length) {
    throw new Error("The frozen Pi host did not discover models and login methods");
  }
  await verifyBuiltinModulesActive();
  const frozenContract = await verifyFrozenDataContract(smokeSourcePath);
  await verifyTabularAttachment(frozenContract.sessionId);
  await verifyRetiredInstaller();
  const workspace = await apiJson(
    `/api/v1/dlcs/dbfox.workspace/operations/binding.create?project_id=${encodeURIComponent(frozenContract.projectId)}`,
    { method: "POST", body: { root_path: workspacePath } },
  );
  await verifyWorkspaceFile(frozenContract.projectId, workspace.binding_generation);

  await restartFrozenSidecar();
  await verifyBuiltinModulesActive();
  await verifyWorkspaceFile(frozenContract.projectId, workspace.binding_generation);
  const reloadedProfiles = await apiJson(
    `/api/v1/dlcs/dbfox.data/operations/profiles.list?project_id=${encodeURIComponent(frozenContract.projectId)}`,
    { method: "POST", body: {} },
  );
  if (!reloadedProfiles.profiles?.some((item) => item.databases?.some((database) => database.id === frozenContract.databaseId))) {
    throw new Error("Frozen sidecar restart did not reload the System Data database resource");
  }
  const reloadedConversation = await apiJson(
    `/api/v1/conversations/${frozenContract.sessionId}`,
  );
  if (!Array.isArray(reloadedConversation.runs) || reloadedConversation.runs.length < 2) {
    throw new Error("Frozen sidecar restart did not reload the durable multi-turn run history");
  }

  const evidence = {
    status: "ok",
    pid: child.pid,
    port,
    health: "healthy",
    authenticated_api: "ok",
    pi_catalog_models: catalog.models.length,
    stale_token_rejected: true,
    schema_sync: "ok",
    catalog_capabilities: "ok",
    readonly_query: "ok",
    result_artifact: "ok",
    tabular_attachment_preview: "ok",
    durable_turns: reloadedConversation.runs.length,
    restart_reload: "ok",
    isolated_worker_protocol: "ok",
    builtin_activation: "exact",
    workspace_file_reload: "ok",
    legacy_installer_rejected: true,
    target_triplet: targetTriplet,
  };
  const reportsDir = join(repositoryRoot, "reports");
  await mkdir(reportsDir, { recursive: true });
  await writeFile(
    join(reportsDir, `product-sidecar-smoke-${targetTriplet}.json`),
    `${JSON.stringify(evidence, null, 2)}\n`,
    "utf8",
  );

  process.stdout.write(`${JSON.stringify(evidence)}\n`);
} finally {
  await stopProcessTree(child);
  await rm(workspacePath, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  if (process.env.DBFOX_SMOKE_KEEP_RUNTIME === "1") {
    process.stderr.write(`Frozen smoke runtime preserved at ${runtimeDir}\n`);
  } else {
    await rm(runtimeDir, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  }
}

function platformTargetTriplet() {
  const architecture = { x64: "x86_64", arm64: "aarch64" }[process.arch];
  const suffix = {
    win32: "pc-windows-msvc",
    darwin: "apple-darwin",
    linux: "unknown-linux-gnu",
  }[process.platform];
  if (!architecture || !suffix) {
    throw new Error(`Unsupported Sidecar target: ${process.platform}/${process.arch}`);
  }
  return `${architecture}-${suffix}`;
}

function verifyFrozenWorkerEntrypoint() {
  const frames = [
    { protocol_version: 1, kind: "handshake" },
    { protocol_version: 1, kind: "request", request: {} },
  ];
  const probe = spawnSync(sidecarPath, ["--tool-worker"], {
    input: frames.map(frame => JSON.stringify(frame)).join("\n") + "\n",
    encoding: "utf8", timeout: 90_000, windowsHide: true,
    env: { ...process.env, DBFOX_RUNTIME_DIR: runtimeDir },
  });
  if (probe.error) throw probe.error;
  const output = probe.stdout.trim().split(/\r?\n/).filter(Boolean).map(line => JSON.parse(line));
  if (probe.status !== 2 || output.length !== 2 || output[0].kind !== "ready"
    || output[1].error_code !== "TOOL_WORKER_INVALID_REQUEST") {
    throw new Error("Frozen isolated worker failed its protocol admission check");
  }
}

function assertControlProtocol(output, selectedPort) {
  const readyLine = output
    .split(/\r?\n/)
    .find((line) => line.startsWith("DBFOX_ENGINE_READY "));
  if (!readyLine) {
    throw new Error(`Frozen sidecar omitted READY control event. stdout: ${output}`);
  }
  let ready;
  try {
    ready = JSON.parse(readyLine.slice("DBFOX_ENGINE_READY ".length));
  } catch (error) {
    throw new Error(`Frozen sidecar emitted invalid READY JSON: ${error}`);
  }
  const requiredCapabilities = ["http", "sse", "problem-details"];
  if (ready.port !== selectedPort
    || ready.protocolVersion !== 1
    || ready.serverInfo?.name !== "dbfox-engine"
    || !ready.serverInfo?.version
    || !requiredCapabilities.every((capability) => ready.capabilities?.includes(capability))) {
    throw new Error(`Frozen sidecar emitted an incompatible READY payload: ${readyLine}`);
  }
  for (const stage of ["migrating", "maintaining", "recovering", "ready"]) {
    const event = `DBFOX_ENGINE_STAGE {"stage":"${stage}"}`;
    if (!output.includes(event)) {
      throw new Error(`Frozen sidecar omitted ${stage} control event. stdout: ${output}`);
    }
  }
}

function launchSidecar(runtimeToken) {
  const processHandle = spawn(sidecarPath, [], {
    cwd: runtimeDir,
    env: {
      ...process.env,
      DBFOX_ENGINE_PORT: String(port),
      DBFOX_ENGINE_TOKEN: runtimeToken,
      DBFOX_RUNTIME_DIR: runtimeDir,
    },
    stdio: ["ignore", "pipe", "pipe"],
    windowsHide: true,
  });
  processHandle.stdout?.setEncoding("utf8");
  processHandle.stdout?.on("data", (chunk) => {
    stdout = `${stdout}${chunk}`.slice(-8000);
  });
  processHandle.stderr?.setEncoding("utf8");
  processHandle.stderr?.on("data", (chunk) => {
    stderr = `${stderr}${chunk}`.slice(-4000);
  });
  return processHandle;
}

async function restartFrozenSidecar() {
  const staleToken = token;
  await stopProcessTree(child);
  token = randomBytes(32).toString("hex");
  stdout = "";
  stderr = "";
  child = launchSidecar(token);
  await Promise.race([
    waitUntilHealthy(child, port, token, () => stderr),
    new Promise((_, reject) => child.once("error", reject)),
  ]);
  assertControlProtocol(stdout, port);
  await expectRejectedToken("/api/v1/health", staleToken);
}

function createSmokeSourceDatabase(databasePath) {
  const script = [
    "import sqlite3, sys",
    "connection = sqlite3.connect(sys.argv[1])",
    "connection.executescript(\"\"\"CREATE TABLE smoke_items (id INTEGER PRIMARY KEY, name TEXT NOT NULL); INSERT INTO smoke_items (id, name) VALUES (1, 'alpha'), (2, 'beta');\"\"\")",
    "connection.commit()",
    "connection.close()",
  ].join("; ");
  const result = spawnSync(resolveSmokePython(), [
    "-c",
    script,
    databasePath,
  ], {
    encoding: "utf8",
    windowsHide: true,
  });
  if (result.error || result.status !== 0) {
    const detail = result.error?.message || result.stderr?.trim() || `exit ${result.status}`;
    throw new Error(`Unable to create the frozen-smoke SQLite source: ${detail}`);
  }
}

function resolveSmokePython() {
  const configured = process.env.SIDECAR_PYTHON || process.env.DBFOX_SMOKE_PYTHON;
  if (!configured) return "python";
  if (isAbsolute(configured)) return configured;
  if (configured.includes("/") || configured.includes("\\")) {
    return resolve(repositoryRoot, configured);
  }
  return configured;
}

async function verifyRetiredInstaller() {
  const disabled = { expectedStatus: 410, expectedCode: "HTTP_ERROR" };
  const archive = { archive_path: join(runtimeDir, "unavailable.dbfox-dlc") };
  await expectApiProblem("/api/v1/dlcs", disabled);
  await expectApiProblem("/api/v1/dlcs/packages/inspect", {
    ...disabled, method: "POST", body: archive,
  });
  await expectApiProblem("/api/v1/dlcs/install", {
    ...disabled, method: "POST", body: archive,
  });
  for (const action of ["enable", "disable"]) {
    await expectApiProblem(`/api/v1/dlcs/dbfox.ecommerce/${action}`, {
      ...disabled, method: "POST",
    });
  }
}

async function verifyWorkspaceFile(projectId, bindingGeneration) {
  const file = await apiJson(
    `/api/v1/dlcs/dbfox.workspace/operations/files.read?project_id=${encodeURIComponent(projectId)}`,
    {
      method: "POST",
      body: { path: "notes.txt", binding_generation: bindingGeneration },
    },
  );
  if (file.content !== "Frozen workspace smoke") {
    throw new Error("Frozen workspace did not read the file from the bound project directory");
  }
}

async function verifyTabularAttachment(sessionId) {
  const uploaded = await fetch(`http://127.0.0.1:${port}/api/v1/conversations/${sessionId}/attachments`, {
    method: "POST",
    headers: {
      "X-Local-Token": token,
      Origin: rendererOrigin,
      "X-File-Name": "orders.jsonl",
      "X-Upload-Key": `smoke-upload-${randomBytes(8).toString("hex")}`,
      "Content-Type": "application/octet-stream",
    },
    body: '{"sku":"0007","quantity":2}\n{"sku":"0008","quantity":1}\n',
    signal: AbortSignal.timeout(15_000),
  });
  if (uploaded.status !== 201) {
    throw new Error(`Frozen attachment upload returned HTTP ${uploaded.status}`);
  }
  const attachment = await uploaded.json();
  const preview = await apiJson(
    `/api/v1/dlcs/dbfox.data/operations/tabular_files.preview?session_id=${encodeURIComponent(sessionId)}`,
    { method: "POST", body: { attachment_id: attachment.id, source_hash: attachment.content_sha256 } },
  );
  if (preview.source?.content_sha256 !== attachment.content_sha256
    || preview.sample_rows?.[0]?.sku !== "0007"
    || preview.columns?.find((column) => column.name === "quantity")?.type !== "BIGINT") {
    throw new Error("Frozen Sidecar could not read the versioned JSONL preview");
  }
}

async function apiJson(path, { method = "GET", body } = {}) {
  const response = await fetch(`http://127.0.0.1:${port}${path}`, {
    method,
    headers: {
      "X-Local-Token": token,
      Origin: rendererOrigin,
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(15_000),
  });
  if (!response.ok) {
    const responseBody = await response.text();
    throw new Error(
      `${method} ${path} returned HTTP ${response.status}: ${responseBody.slice(0, 500)}\n${stderr}`,
    );
  }
  return response.json();
}

async function expectApiProblem(path, {
  method = "GET",
  body,
  expectedStatus,
  expectedCode,
}) {
  const response = await fetch(`http://127.0.0.1:${port}${path}`, {
    method,
    headers: {
      "X-Local-Token": token,
      Origin: rendererOrigin,
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(15_000),
  });
  const responseBody = await response.json();
  if (response.status !== expectedStatus || responseBody.code !== expectedCode) {
    throw new Error(
      `${method} ${path} returned HTTP ${response.status}/${responseBody.code}, expected ${expectedStatus}/${expectedCode}: ${JSON.stringify(responseBody).slice(0, 500)}`,
    );
  }
  return responseBody;
}

async function verifyFrozenDataContract(databasePath) {
  const project = await apiJson("/api/v1/projects", {
    method: "POST",
    body: { name: "Frozen System Data smoke" },
  });
  if (!project.id) throw new Error("Frozen Project creation returned no id");

  const profile = await apiJson(
    `/api/v1/dlcs/dbfox.data/operations/profiles.create?project_id=${encodeURIComponent(project.id)}`,
    {
      method: "POST",
      body: {
        name: "Frozen smoke SQLite",
        provider: "sqlite",
        is_read_only: true,
        environment: "test",
        initial_database_name: databasePath,
        initial_database_display_name: "smoke-source.sqlite",
      },
    },
  );
  const database = profile.databases?.[0];
  if (!database?.id) throw new Error("System Data profile creation returned no database resource");

  const sync = await apiJson(
    `/api/v1/dlcs/dbfox.data/operations/catalog.refresh?project_id=${encodeURIComponent(project.id)}`,
    {
    method: "POST",
      body: { database_id: database.id },
    },
  );
  if (sync.status !== "ready" || !Number.isInteger(sync.table_count) || sync.table_count < 1) {
    throw new Error(`Frozen schema sync returned an invalid result: ${JSON.stringify(sync)}`);
  }
  const overview = await apiJson(
    `/api/v1/dlcs/dbfox.data/operations/catalog.overview?project_id=${encodeURIComponent(project.id)}`,
    { method: "POST", body: { database_id: database.id } },
  );
  if (!overview.resource_version
    || !overview.capabilities?.includes("sql_queryable")
    || overview.capabilities.includes("writable")) {
    throw new Error("Frozen catalog did not declare the versioned read-only SQL source contract");
  }
  const tables = await apiJson(
    `/api/v1/dlcs/dbfox.data/operations/catalog.tables?project_id=${encodeURIComponent(project.id)}`,
    { method: "POST", body: { database_id: database.id, limit: 50 } },
  );
  if (!tables.tables?.some((table) => table.table_name === "smoke_items")) {
    throw new Error(
      `Frozen schema catalog omitted smoke_items: ${JSON.stringify(tables)}`,
    );
  }

  const first = await apiJson(
    `/api/v1/dlcs/dbfox.data/operations/console.execute?project_id=${encodeURIComponent(project.id)}`,
    {
    method: "POST",
    body: {
      database_id: database.id,
      sql: "SELECT id, name FROM smoke_items ORDER BY id",
      question: "Frozen result contract",
      execution_id: `smoke-query-${randomBytes(8).toString("hex")}`,
    },
  });
  const sessionId = first.session_id;
  if (!sessionId || !first.result_artifact_id || !first.run_id) {
    throw new Error("Frozen console query omitted its durable Session/Run/Artifact chain");
  }
  const page = await apiJson(`/api/v1/artifacts/${first.result_artifact_id}/representations/dbfox.dataframe.v1/read`, {
    method: "POST",
    body: {
      operation: "page",
      parameters: { page: 1, page_size: 10, count_mode: "exact" },
    },
  });
  const nameField = page.payload?.fields?.find((field) => field.name === "name");
  if (page.payload?.row_count !== 2 || nameField?.values?.[0] !== "alpha") {
    throw new Error(`Frozen Result representation could not be read: ${JSON.stringify(page)}`);
  }

  const second = await apiJson(
    `/api/v1/dlcs/dbfox.data/operations/console.execute?project_id=${encodeURIComponent(project.id)}`,
    {
    method: "POST",
    body: {
      database_id: database.id,
      sql: "SELECT COUNT(*) AS total FROM smoke_items",
      question: "Frozen durable second turn",
      session_id: sessionId,
      execution_id: `smoke-query-${randomBytes(8).toString("hex")}`,
    },
  });
  if (!second.run_id || second.run_id === first.run_id) {
    throw new Error("Frozen durable second turn did not create an independent run");
  }
  const snapshot = await apiJson(`/api/v1/conversations/${sessionId}`);
  if (!Array.isArray(snapshot.runs) || snapshot.runs.length < 2) {
    throw new Error("Frozen conversation projection omitted durable multi-turn history");
  }
  return { databaseId: database.id, projectId: project.id, sessionId };
}

async function verifyBuiltinModulesActive() {
  const activation = await apiJson("/api/v1/dlcs/activation");
  const expected = ["dbfox.data", "dbfox.visualization", "dbfox.workspace"];
  const active = activation.active_dlcs ?? [];
  const activeIds = active.map((item) => item.dlc_id).sort();
  if (active.some((item) => !item.builtin)
    || activeIds.length !== expected.length
    || activeIds.some((id, index) => id !== expected[index])) {
    throw new Error(
      `Frozen activation does not match the three product modules: ${JSON.stringify(activation)}\n${stderr}`,
    );
  }
}

async function expectRejectedToken(path, rejectedToken) {
  const headers = { Origin: rendererOrigin };
  if (rejectedToken) headers["X-Local-Token"] = rejectedToken;
  const response = await fetch(`http://127.0.0.1:${port}${path}`, {
    headers,
    signal: AbortSignal.timeout(5000),
  });
  if (response.status !== 401) {
    throw new Error(`${path} rejected-token probe returned HTTP ${response.status}, expected 401`);
  }
}

async function reservePort() {
  const server = net.createServer();
  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });
  const address = server.address();
  const selected = typeof address === "object" && address ? address.port : 0;
  await new Promise((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
  if (!selected) throw new Error("Unable to reserve a local smoke-test port");
  return selected;
}

async function waitUntilHealthy(processHandle, selectedPort, token, capturedStderr) {
  const deadline = Date.now() + 150_000;
  while (Date.now() < deadline) {
    if (processHandle.exitCode !== null) {
      throw new Error(
        `Frozen sidecar exited before health check (code ${processHandle.exitCode}): ${capturedStderr()}`,
      );
    }
    try {
      const response = await fetch(`http://127.0.0.1:${selectedPort}/api/v1/health`, {
        headers: {
          "X-Local-Token": token,
          Origin: rendererOrigin,
        },
        signal: AbortSignal.timeout(2000),
      });
      if (response.ok && (await response.json()).status === "healthy") return;
    } catch {
      // The one-file executable needs a few seconds to unpack and migrate its database.
    }
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  throw new Error(`Frozen sidecar health check timed out: ${capturedStderr()}`);
}

async function stopProcessTree(processHandle) {
  if (!processHandle.pid || processHandle.exitCode !== null) return;
  if (process.platform === "win32") {
    spawnSync("taskkill", ["/PID", String(processHandle.pid), "/T", "/F"], {
      stdio: "ignore",
      windowsHide: true,
    });
  } else {
    processHandle.kill("SIGTERM");
  }
  if (processHandle.exitCode !== null) return;
  await Promise.race([
    new Promise((resolve) => processHandle.once("exit", resolve)),
    new Promise((resolve) => setTimeout(resolve, 5000)),
  ]);
}
