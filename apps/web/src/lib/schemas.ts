import { z } from "zod";
export const meSchema = z.object({ id: z.string(), email: z.string(), display_name: z.string().optional(), roles: z.array(z.enum(["admin", "editor", "viewer"])), spaces: z.array(z.string()) });
export const statusSchema = z.enum(["pending", "parsing", "chunking", "embedding", "ready", "failed", "archived", "deleted"]);
export const documentSchema = z.object({ id: z.string(), space_id: z.string(), slug: z.string(), title: z.string(), doc_type: z.string(), status: statusSchema, current_version: z.number(), created_at: z.string(), updated_at: z.string(), owner: z.object({ id: z.string().optional(), display_name: z.string().optional() }).nullish(), department: z.string().optional(), folder_id: z.string().nullish(), tags: z.array(z.string()).optional(), chunk_count: z.number().optional(), page_count: z.number().optional() });
export const refSchema = z.object({ document_id: z.string(), accessible: z.boolean(), title: z.string().optional(), slug: z.string().optional(), space_id: z.string().optional() });
export const spaceSchema = z.object({ id: z.string(), slug: z.string(), title: z.string(), doc_count: z.number().optional() });
export type TocNode = { title: string; level: number; anchor: string; children?: TocNode[] };
const tocSchema: z.ZodType<TocNode> = z.lazy(() => z.object({ title: z.string(), level: z.number(), anchor: z.string(), children: z.array(tocSchema).optional() }));
export const chunkSchema = z.object({ chunk_id: z.string(), heading_path: z.string(), anchor: z.string(), char_start: z.number().optional(), char_end: z.number().optional(), page_from: z.number().optional(), page_to: z.number().optional() });
export const contentSchema = z.object({ document_id: z.string(), version_no: z.number(), title: z.string(), markdown: z.string(), toc: z.array(tocSchema), chunks: z.array(chunkSchema), etag: z.string() });
export const versionSchema = z.object({ id: z.string(), document_id: z.string(), version_no: z.number(), sha256: z.string(), status: statusSchema, is_current: z.boolean(), created_at: z.string(), change_summary: z.string().optional() });
export const processingSchema = z.object({ document_id: z.string(), status: statusSchema, stage: z.string().optional(), progress: z.number().min(0).max(100).optional(), error: z.string().optional() });
export const ticketSchema = z.object({ upload_id: z.string(), presigned_url: z.string().url(), method: z.literal("PUT"), headers: z.record(z.string()).optional(), expires_at: z.string(), max_size: z.number() });
export const acceptedSchema = z.object({ document_id: z.string(), version_id: z.string(), status: statusSchema });
export const sessionSchema = z.object({ id: z.string(), user_id: z.string(), title: z.string().optional(), created_at: z.string(), updated_at: z.string(), message_count: z.number() });
export const citationSchema = z.object({ index: z.number(), document_id: z.string(), title: z.string(), anchor: z.string(), slug: z.string().optional(), space_id: z.string().optional(), heading_path: z.string().optional(), page_from: z.number().optional() });
export const messageSchema = z.object({ id: z.string(), session_id: z.string(), role: z.enum(["user", "assistant"]), content: z.string(), created_at: z.string(), citations: z.array(citationSchema).optional(), finish_reason: z.enum(["stop", "length", "no_answer", "error"]).optional(), degraded: z.boolean().optional() });
export const auditSchema = z.object({ event_id: z.string(), occurred_at: z.string(), action: z.string(), outcome: z.enum(["success", "denied", "failure"]), entity_type: z.string().optional(), entity_id: z.string().optional(), actor: z.object({ type: z.string(), id: z.string(), display_name: z.string().optional() }).optional(), details: z.record(z.unknown()).optional(), trace_id: z.string().optional() }).passthrough();
export const page = <T extends z.ZodTypeAny>(item: T) => z.object({ items: z.array(item), next_cursor: z.string().nullish() });
export type Document = z.infer<typeof documentSchema>;
export type Citation = z.infer<typeof citationSchema>;
export type Message = z.infer<typeof messageSchema>;
export type DocumentRef = z.infer<typeof refSchema>;
export const folderSchema = z.object({ id: z.string(), space_id: z.string(), name: z.string(), parent_id: z.string().nullish(), document_count: z.number().optional(), created_at: z.string(), updated_at: z.string() });
export type Folder = z.infer<typeof folderSchema>;
export const userSchema = meSchema.extend({ display_name: z.string(), created_at: z.string().optional(), updated_at: z.string().optional() });
export const searchHitSchema = z.object({
  chunk_id: z.string(), document_id: z.string(), version_id: z.string(), space_id: z.string(),
  heading_path: z.string(), text: z.string().optional(), anchor: z.string().optional(),
  score_fused: z.number(), score_rerank: z.number().optional(), rank: z.number(),
  page_from: z.number().optional(), page_to: z.number().optional(),
});
export const searchResponseSchema = z.object({ results: z.array(searchHitSchema), total_candidates: z.number(), timings: z.object({ total_ms: z.number() }) });

// --- Фаза C: датасеты и обучение ---
export const datasetStatusSchema = z.enum(["draft", "ready", "archived"]);
export const exampleStatusSchema = z.enum(["draft", "pending", "approved", "rejected"]);
export const datasetSchema = z.object({
  id: z.string(), name: z.string(), description: z.string().optional(), status: datasetStatusSchema,
  version: z.number(), examples_total: z.number(), examples_pending: z.number(),
  examples_approved: z.number(), created_by: z.string().optional(),
  created_at: z.string(), updated_at: z.string(),
});
export const exampleSchema = z.object({
  id: z.string(), dataset_id: z.string(), question: z.string(), reference_answer: z.string(),
  bad_answer: z.string().nullish(), source_document: z.string().nullish(), source_version: z.string().nullish(),
  source_url: z.string().nullish(), category: z.string().nullish(), department: z.string().nullish(),
  author: z.string(), status: exampleStatusSchema, reviewed_by: z.string().nullish(),
  reviewed_at: z.string().nullish(), created_at: z.string(), updated_at: z.string(),
});
export const importPreviewSchema = z.object({
  columns: z.array(z.string()), total_rows: z.number(), sample: z.array(z.record(z.unknown())),
  suggested_mapping: z.record(z.string()),
});
export const importResultSchema = z.object({
  created: z.number(), skipped: z.number(),
  errors: z.array(z.object({ row: z.number(), message: z.string() })),
});
export const trainingJobSchema = z.object({
  id: z.string(), dataset_id: z.string(), dataset_version: z.number().optional(),
  base_model: z.string(), method: z.enum(["sft", "lora", "qlora"]),
  status: z.enum(["queued", "running", "succeeded", "failed", "cancelled"]),
  progress: z.object({
    step: z.number(), total_steps: z.number(), epoch: z.number(),
    loss: z.number().nullish(), val_loss: z.number().nullish(), gpu_mem_gb: z.number().nullish(),
  }),
  hyperparams: z.record(z.unknown()).optional(), examples_used: z.number().optional(),
  artifact_uri: z.string().nullish(), mock: z.boolean(), error: z.string().nullish(),
  created_at: z.string(), started_at: z.string().nullish(), finished_at: z.string().nullish(),
  log: z.array(z.object({ at: z.string(), level: z.string().optional(), message: z.string() })).optional(),
});
export const trainingMetaSchema = z.object({
  base_models: z.array(z.object({ id: z.string(), label: z.string(), params_b: z.number(), recommended_method: z.string() })),
  methods: z.array(z.object({ id: z.string(), label: z.string(), description: z.string().optional() })),
  gpu: z.object({ name: z.string(), memory_gb: z.number(), available: z.boolean() }).optional(),
});
export const datasetPage = page(datasetSchema);
export const examplePage = page(exampleSchema);
export const trainingJobPage = page(trainingJobSchema);
export type Dataset = z.infer<typeof datasetSchema>;
export type Example = z.infer<typeof exampleSchema>;
export type TrainingJob = z.infer<typeof trainingJobSchema>;
export type ImportPreview = z.infer<typeof importPreviewSchema>;
export type TrainingMeta = z.infer<typeof trainingMetaSchema>;

// --- Фаза C: оценка моделей ---
export const evalMetricsSchema = z.object({
  accuracy: z.number().nullish(), groundedness: z.number().nullish(),
  citation_quality: z.number().nullish(), baseline_accuracy: z.number().nullish(),
  baseline_groundedness: z.number().nullish(),
});
export const evalRunSchema = z.object({
  id: z.string(), dataset_id: z.string(), dataset_version: z.number().optional(),
  baseline_model: z.string(), candidate_model: z.string(),
  status: z.enum(["queued", "running", "succeeded", "failed", "cancelled"]),
  progress: z.object({ completed: z.number(), total: z.number(), current_question: z.string().nullish() }),
  metrics: evalMetricsSchema, mock: z.boolean(), error: z.string().nullish(),
  created_at: z.string(), started_at: z.string().nullish(), finished_at: z.string().nullish(),
});
export const evalCaseSchema = z.object({
  id: z.string(), run_id: z.string(), question: z.string(), expected: z.string(),
  baseline_answer: z.string(), candidate_answer: z.string(),
  verdict: z.enum(["ok", "wrong", "missing_source"]),
  baseline_ok: z.boolean(), candidate_ok: z.boolean(),
  source_document: z.string().nullish(), created_at: z.string(),
});
export const evalMetaSchema = z.object({
  models: z.array(z.object({ id: z.string(), label: z.string(), kind: z.string() })),
  metrics: z.array(z.object({ id: z.string(), label: z.string(), description: z.string().optional() })),
});
export const evalRunPage = page(evalRunSchema);
export const evalCasePage = page(evalCaseSchema);
export type EvalRun = z.infer<typeof evalRunSchema>;
export type EvalCase = z.infer<typeof evalCaseSchema>;
export type EvalMeta = z.infer<typeof evalMetaSchema>;

// --- Фаза C: реестр моделей ---
export const modelMetricsSchema = z.object({
  accuracy: z.number().nullish(), groundedness: z.number().nullish(), citation_quality: z.number().nullish(),
});
export const registryModelSchema = z.object({
  id: z.string(), alias: z.string(), kind: z.enum(["base", "adapter"]), base_model: z.string(),
  version: z.number(), status: z.enum(["registered", "evaluated", "deployed", "retired"]),
  artifact_uri: z.string().nullish(), dataset_id: z.string().nullish(), evaluation_id: z.string().nullish(),
  metrics: modelMetricsSchema.optional(), created_by: z.string().optional(),
  created_at: z.string(), deployed_at: z.string().nullish(), retired_at: z.string().nullish(),
});
export const activeDeploymentSchema = z.object({
  alias: z.string(), model_version_id: z.string(), version: z.number(), base_model: z.string(),
  kind: z.enum(["base", "adapter"]).optional(), evaluation_id: z.string().nullish(),
  metrics: modelMetricsSchema.optional(), deployed_at: z.string(), deployed_by: z.string().optional(),
});
export const deploymentSchema = z.object({
  id: z.string(), alias: z.string(), model_version_id: z.string(),
  action: z.enum(["deploy", "rollback"]), previous_version_id: z.string().nullish(),
  actor: z.string(), note: z.string().nullish(), created_at: z.string(),
});
export const registryMetaSchema = z.object({
  aliases: z.array(z.string()), base_models: z.array(z.string()), statuses: z.array(z.string()),
});
export const registryModelPage = page(registryModelSchema);
export const deploymentPage = page(deploymentSchema);
export const activeListSchema = z.object({ items: z.array(activeDeploymentSchema) });
export type RegistryModel = z.infer<typeof registryModelSchema>;
export type ActiveDeployment = z.infer<typeof activeDeploymentSchema>;
export type Deployment = z.infer<typeof deploymentSchema>;
export type RegistryMeta = z.infer<typeof registryMetaSchema>;
