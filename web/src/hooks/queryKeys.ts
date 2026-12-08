import type { components } from "../api/schema";

export type PatientStatus = components["schemas"]["PatientSummary"]["status"];
export type ConsultationStatus =
  components["schemas"]["ConsultationSummary"]["status"];
export type ConsultationFilterKey = "open" | ConsultationStatus;
export type EscalationStatus =
  components["schemas"]["EscalationDetail"]["status"];
export type EscalationReason =
  components["schemas"]["EscalationDetail"]["reason"];

export const queryKeys = {
  patientsRoot: ["patients"] as const,
  patientsList: (filters: { status: PatientStatus | "all"; search: string }) =>
    ["patients", "list", filters.status, filters.search] as const,
  patientDetail: (id: string) => ["patients", "detail", id] as const,
  patientMetrics: (id: string, metricKey: string | null, days: number) =>
    ["patients", "metrics", id, metricKey ?? "all", days] as const,
  patientTriage: (id: string) => ["patients", "triage", id] as const,
  planVersions: (patientId: string) =>
    ["patients", "plan-versions", patientId] as const,
  protocols: ["protocols"] as const,
  protocolDetail: (id: string) => ["protocols", "detail", id] as const,
  consultationsRoot: ["consultations"] as const,
  consultationsList: (
    status: ConsultationFilterKey,
    patientId: string | null = null,
  ) => ["consultations", "list", status, patientId ?? "all"] as const,
  consultationDetail: (id: string) => ["consultations", "detail", id] as const,
  escalationsRoot: ["escalations"] as const,
  escalationsList: (
    status: EscalationStatus | "all",
    reason: EscalationReason | "all",
    patientId: string | null = null,
  ) => ["escalations", "list", status, reason, patientId ?? "all"] as const,
  metricsOverviewRoot: ["metrics", "overview"] as const,
  metricsOverview: (days: number) => ["metrics", "overview", days] as const,
  llmArtifact: (id: string) => ["llm-artifacts", id] as const,
} as const;
