import {
  catalogApiV1PiCatalogGet,
  startApiV1PiLoginPost,
  pollApiV1PiLoginLoginIdGet,
  respondApiV1PiLoginLoginIdPost,
  cancelApiV1PiLoginLoginIdDelete,
  logoutApiV1PiCredentialsCredentialIdDelete,
} from "./generated/sdk.gen";

export type { LoginState as PiLogin } from "./generated/types.gen";

export async function piCatalog({ signal }: { signal: AbortSignal }) {
  return (await catalogApiV1PiCatalogGet({ signal, throwOnError: true })).data;
}

export const piLogin = {
  async start(provider: string, api_key?: string) {
    return (await startApiV1PiLoginPost({ body: { provider, api_key }, throwOnError: true })).data;
  },
  async read(login_id: string) {
    return (await pollApiV1PiLoginLoginIdGet({ path: { login_id }, throwOnError: true })).data;
  },
  async answer(login_id: string, answer: string) {
    return (await respondApiV1PiLoginLoginIdPost({ path: { login_id }, body: { answer }, throwOnError: true })).data;
  },
  async cancel(login_id: string) {
    await cancelApiV1PiLoginLoginIdDelete({ path: { login_id }, throwOnError: true });
  },
  async logout(credential_id: string) {
    await logoutApiV1PiCredentialsCredentialIdDelete({ path: { credential_id }, throwOnError: true });
  },
};
