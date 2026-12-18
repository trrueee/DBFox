import {
  listExecutionJobsApiV1ConversationsConversationIdExecutionJobsGet,
  readExecutionJobApiV1ConversationsConversationIdExecutionJobsJobIdGet,
} from "./generated/sdk.gen";

export const localExecutionApi = {
  async list(conversationId: string, signal: AbortSignal) {
    const { data } = await listExecutionJobsApiV1ConversationsConversationIdExecutionJobsGet({
      path: { conversation_id: conversationId }, signal, throwOnError: true,
    });
    return data;
  },
  async read(conversationId: string, jobId: string, after: number, tail: boolean, signal: AbortSignal) {
    const { data } = await readExecutionJobApiV1ConversationsConversationIdExecutionJobsJobIdGet({
      path: { conversation_id: conversationId, job_id: jobId },
      query: { after, tail },
      signal, throwOnError: true,
    });
    return data;
  },
};
