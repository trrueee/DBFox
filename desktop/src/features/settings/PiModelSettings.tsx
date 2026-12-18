import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { SettingsContent, SettingsField, SettingsSection } from "../../components/settings";
import { Button } from "../../components/ui";
import { useSavedApiConfig } from "../../hooks/useSavedApiConfig";
import { getStoredApiConfig, saveStoredApiConfig } from "../../lib/llmConfig";
import { openUserConfirmedExternalHttpsUrl, parseExternalHttpsUrl } from "../../lib/externalNavigation";
import { piCatalog, piLogin, type PiLogin } from "../../lib/api/pi";

export function PiModelSettings({ showToast }: { showToast: (message: string) => void }) {
  const { pi: accounts = [] } = useSavedApiConfig();
  const active = accounts.find(account => account.active);
  const [expanded, setExpanded] = useState(Boolean(accounts.length));
  const catalog = useQuery({ queryKey: ["pi-catalog"], queryFn: piCatalog, enabled: expanded, retry: false });
  const [provider, setProvider] = useState(active?.provider ?? accounts[0]?.provider ?? "");
  const pi = accounts.find(account => account.provider === provider);
  const [model, setModel] = useState(pi?.model ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [login, setLogin] = useState<PiLogin>();
  const [answering, setAnswering] = useState(false);
  const answer = useRef<{ prompt: PiLogin; value: string } | null>(null);
  const secret = useRef<HTMLInputElement>(null);
  const operation = useRef<AbortController | null>(null);
  const providers = [...new Set([...accounts.map(account => account.provider),
    ...(catalog.data?.models.map(entry => entry.provider) ?? [])])].sort();
  const models = catalog.data?.models.filter(entry => entry.provider === provider) ?? [];
  const url = login?.url && parseExternalHttpsUrl(login.url);
  const oauth = catalog.data?.oauth.includes(provider);
  const apiKey = catalog.data?.api_key.includes(provider);

  useEffect(() => () => operation.current?.abort(), []);

  function activate(credentialId: string) {
    const config = getStoredApiConfig();
    const others = config.pi?.filter(account => account.provider !== provider) ?? [];
    saveStoredApiConfig({ ...config, pi: [
      { provider, model, credentialId, active: true },
      ...others.map(account => ({ ...account, active: false })),
    ] });
    showToast(`新请求将使用 ${provider} / ${model}`);
  }

  async function authenticate(useKey: boolean) {
    if (busy) return;
    const controller = new AbortController();
    operation.current = controller;
    const signal = controller.signal;
    const input = secret.current?.value.trim() ?? "";
    if (secret.current) secret.current.value = "";
    setBusy(true);
    setError("");
    try {
      let state = await piLogin.start(provider, useKey ? input : undefined);
      while (state.status === "pending" || state.status === "prompt") {
        if (signal.aborted) {
          await piLogin.cancel(state.login_id);
          return;
        }
        setLogin(state);
        await new Promise(resolve => setTimeout(resolve, 1000));
        if (signal.aborted) continue;
        // Browser callbacks may finish while Pi is also accepting a manual code.
        // Serialize replies with polling and never replay an uncertain POST.
        const reply = answer.current;
        if (reply && state.status === "prompt" && reply.prompt.message === state.message) {
          answer.current = null;
          try {
            state = await piLogin.answer(state.login_id, reply.value);
          } catch {
            state = await piLogin.read(state.login_id);
            if (state.status === "prompt") setError("未确认登录答复，请检查授权状态。");
          }
        } else {
          if (reply) answer.current = null;
          state = await piLogin.read(state.login_id);
        }
        if (reply) setAnswering(false);
      }
      if (signal.aborted) {
        if (state.credential_id) await piLogin.logout(state.credential_id);
        else await piLogin.cancel(state.login_id);
        return;
      }
      setLogin(undefined);
      if (state.status === "done" && state.credential_id) activate(state.credential_id);
      else setError("登录失败，请检查提供方和凭据。");
    } catch {
      setError("无法确认登录状态，请检查服务连接。");
    } finally {
      answer.current = null;
      setAnswering(false);
      setBusy(false);
    }
  }

  async function disconnect() {
    if (busy) operation.current?.abort();
    else operation.current = null;
    setError("");
    try {
      if (login && !busy) await piLogin.cancel(login.login_id);
      setLogin(undefined);
      if (pi) {
        setBusy(true);
        await piLogin.logout(pi.credentialId);
        const config = getStoredApiConfig();
        saveStoredApiConfig({ ...config, pi: config.pi?.filter(account => account.credentialId !== pi.credentialId) });
        showToast("已移除 Pi 凭据");
      }
    } catch {
      setError("未能确认凭据移除或登录取消，请重试。");
    } finally {
      if (pi) setBusy(false);
    }
  }

  return <SettingsContent>
    <SettingsSection title="Pi 原生模型"
      description={active ? `当前使用 ${active.provider} / ${active.model}` : "启用后，新请求将发送至所选提供方。"}
      trailing={<Button type="button" size="sm" variant="secondary" disabled={Boolean(login) || busy}
        onClick={() => setExpanded(!expanded)}>{expanded ? "收起" : "选择模型"}</Button>}>
      {expanded && <>
        {catalog.isPending && <p>正在读取 Pi 模型目录…</p>}
        {catalog.isError && <Button size="sm" onClick={() => void catalog.refetch()}>重试读取 Pi 目录</Button>}
        {catalog.data && <>
          <SettingsField label="Pi 提供方" htmlFor="pi-provider">
            <select className="hifi-settings-input" id="pi-provider" value={provider} disabled={busy || Boolean(login)}
              onChange={event => {
                setProvider(event.target.value);
                setModel(accounts.find(account => account.provider === event.target.value)?.model ?? "");
                setError("");
              }}>
              <option value="">选择提供方</option>
              {providers.map(id => <option key={id} value={id}>{id}{accounts.some(account => account.provider === id) ? " · 已登录" : ""}</option>)}
            </select>
          </SettingsField>
          <SettingsField label="Pi 模型" htmlFor="pi-model">
            <select className="hifi-settings-input" id="pi-model" value={model} disabled={!provider || busy || Boolean(login)}
              onChange={event => setModel(event.target.value)}>
              <option value="">选择模型</option>
              {models.map(entry => <option key={entry.id} value={entry.id}>{entry.name} · {entry.id}</option>)}
            </select>
          </SettingsField>
        </>}
        {model && !pi && <>
          {login?.message && <p role="status">{login.message}</p>}
          {url && <Button size="sm" variant="secondary" onClick={async () => {
            if (!await openUserConfirmedExternalHttpsUrl(url.href)) setError("无法打开浏览器，请在桌面端登录。");
          }}>打开 {url.hostname} 授权页</Button>}
          {((!login && apiKey) || login?.status === "prompt") && <SettingsField label={login ? "登录答复" : "Pi API Key"} htmlFor="pi-secret">
            <input key={provider + (login?.login_id ?? "")} ref={secret} id="pi-secret" type="password"
              disabled={login ? answering || !busy : busy} autoComplete="off" className="hifi-settings-input" />
          </SettingsField>}
        </>}
        <div className="pi-model-actions">
          {pi ? <>
            <Button size="sm" disabled={busy || !models.some(entry => entry.id === model)}
              onClick={() => activate(pi.credentialId)}>使用此模型</Button>
            {pi.active && <Button size="sm" variant="secondary" disabled={busy}
              onClick={() => saveStoredApiConfig({ ...getStoredApiConfig(), pi: accounts.map(account => ({ ...account, active: false })) })}>
              恢复默认服务
            </Button>}
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => void disconnect()}>移除凭据</Button>
          </> : login ? <>
            {login.status === "prompt" && <Button size="sm" disabled={answering || !busy} onClick={() => {
              if (!secret.current || answer.current) return;
              answer.current = { prompt: login, value: secret.current.value.trim() };
              secret.current.value = "";
              setAnswering(true);
              setError("");
            }}>提交答复</Button>}
            <Button size="sm" variant="secondary" onClick={() => void disconnect()}>取消登录</Button>
          </> : model && <>
            {apiKey && <Button size="sm" disabled={busy} onClick={() => {
              if (!secret.current?.value.trim()) return setError("请输入 API Key。");
              void authenticate(true);
            }}>{busy ? "正在登录…" : "使用 API Key"}</Button>}
            {oauth && <Button size="sm" variant="secondary" disabled={busy} onClick={() => void authenticate(false)}>OAuth 登录</Button>}
          </>}
        </div>
        {error && <p role="alert">{error}</p>}
      </>}
    </SettingsSection>
  </SettingsContent>;
}
