import {
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

import { apiClient, extractApiError } from "../api/client";
import type { components } from "../api/schema";
import { queryKeys, type PatientStatus } from "./queryKeys";

export type { PatientStatus } from "./queryKeys";
export type TriageLevel = components["schemas"]["TriageLevel"];
export type PlanItemKind = components["schemas"]["PlanItemKind"];
export type PlanStatus = components["schemas"]["PlanSummaryResponse"]["status"];
export type QuietHoursSchema = components["schemas"]["QuietHoursSchema"];
export type PatientSummary = components["schemas"]["PatientSummary"];
export type PatientListResponse = components["schemas"]["PatientListResponse"];
export type PatientDetailResponse =
  components["schemas"]["PatientDetailResponse"];
export type CreatePatientRequest =
  components["schemas"]["CreatePatientRequest"];
export type CreatePatientResponse =
  components["schemas"]["CreatePatientResponse"];
export type UpdatePatientRequest =
  components["schemas"]["UpdatePatientRequest"];
export type InviteResponse = components["schemas"]["InviteResponse"];
export type AdherenceSummaryResponse =
  components["schemas"]["AdherenceSummaryResponse"];
export type CheckinAnswerItemResponse =
  components["schemas"]["CheckinAnswerItemResponse"];
export type CheckinBriefResponse =
  components["schemas"]["CheckinBriefResponse"];
export type DoseLogEntryResponse =
  components["schemas"]["DoseLogEntryResponse"];
export type MetricDefResponse = components["schemas"]["MetricDefResponse"];
export type MetricEntryResponse = components["schemas"]["MetricEntryResponse"];
export type PatientMetricsResponse =
  components["schemas"]["PatientMetricsResponse"];
export type TriageSessionDetail = components["schemas"]["TriageSessionDetail"];
export type TriageListResponse = components["schemas"]["TriageListResponse"];
export type PlanSummaryResponse = components["schemas"]["PlanSummaryResponse"];
export type PlanVersionDetail = components["schemas"]["PlanVersionDetail"];
export type PlanVersionListResponse =
  components["schemas"]["PlanVersionListResponse"];
export type CreatePlanVersionRequest =
  components["schemas"]["CreatePlanVersionRequest"];
export type CreatePlanVersionResponse =
  components["schemas"]["CreatePlanVersionResponse"];
export type PlanPauseRequest = components["schemas"]["PlanPauseRequest"];
export type PlanPauseResponse = components["schemas"]["PlanPauseResponse"];
export type PlanCompleteResponse =
  components["schemas"]["PlanCompleteResponse"];
export type ProtocolTemplateSummary =
  components["schemas"]["ProtocolTemplateSummary"];
export type ProtocolTemplateDetail =
  components["schemas"]["ProtocolTemplateDetail"];
export type ProtocolSpec = components["schemas"]["ProtocolSpec"];

export interface PatientsFilterParams {
  status: PatientStatus | "all";
  search: string;
  limit?: number;
}

export function usePatientsInfinite({
  status,
  search,
  limit = 20,
}: PatientsFilterParams) {
  const normalizedSearch = search.trim();

  return useInfiniteQuery({
    queryKey: queryKeys.patientsList({ status, search: normalizedSearch }),
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam, signal }) => {
      const query: {
        status?: PatientStatus;
        search?: string;
        cursor?: string;
        limit: number;
      } = { limit };

      if (status !== "all") {
        query.status = status;
      }
      if (normalizedSearch.length > 0) {
        query.search = normalizedSearch;
      }
      if (pageParam !== null) {
        query.cursor = pageParam;
      }

      const { data, error, response } = await apiClient.GET(
        "/api/v1/patients",
        {
          params: { query },
          signal,
        },
      );
      if (!data) {
        throw extractApiError(error, response);
      }
      return data;
    },
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
  });
}

export function useCreatePatient() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (body: CreatePatientRequest) => {
      const { data, error, response } = await apiClient.POST(
        "/api/v1/patients",
        { body },
      );
      if (!data) {
        throw extractApiError(error, response);
      }
      return data;
    },
    onSuccess: async () => {
      await queryClient.invalidateQueries({
        queryKey: queryKeys.patientsRoot,
      });
    },
  });
}

export function usePatientDetail(id: string | undefined) {
  return useQuery({
    queryKey: queryKeys.patientDetail(id ?? ""),
    enabled: Boolean(id),
    queryFn: async ({ signal }) => {
      if (!id) {
        throw new Error("Patient id is required");
      }
      const { data, error, response } = await apiClient.GET(
        "/api/v1/patients/{id}",
        {
          params: { path: { id } },
          signal,
        },
      );
      if (!data) {
        throw extractApiError(error, response);
      }
      return data;
    },
  });
}

export function usePatientMetrics(
  id: string | undefined,
  metricKey: string | null,
  days = 30,
) {
  return useQuery({
    queryKey: queryKeys.patientMetrics(id ?? "", metricKey, days),
    enabled: Boolean(id),
    placeholderData: keepPreviousData,
    queryFn: async ({ signal }) => {
      if (!id) {
        throw new Error("Patient id is required");
      }
      const query: { metric_key?: string; days: number } = { days };
      if (metricKey !== null && metricKey.length > 0) {
        query.metric_key = metricKey;
      }

      const { data, error, response } = await apiClient.GET(
        "/api/v1/patients/{id}/metrics",
        {
          params: {
            path: { id },
            query,
          },
          signal,
        },
      );
      if (!data) {
        throw extractApiError(error, response);
      }
      return data;
    },
  });
}

export function usePatientTriageInfinite(id: string | undefined, limit = 20) {
  return useInfiniteQuery({
    queryKey: queryKeys.patientTriage(id ?? ""),
    enabled: Boolean(id),
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam, signal }) => {
      if (!id) {
        throw new Error("Patient id is required");
      }
      const query: { cursor?: string; limit: number } = { limit };
      if (pageParam !== null) {
        query.cursor = pageParam;
      }

      const { data, error, response } = await apiClient.GET(
        "/api/v1/patients/{id}/triage",
        {
          params: {
            path: { id },
            query,
          },
          signal,
        },
      );
      if (!data) {
        throw extractApiError(error, response);
      }
      return data;
    },
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
  });
}

export function useCreatePatientInvite(patientId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async () => {
      const { data, error, response } = await apiClient.POST(
        "/api/v1/patients/{id}/invites",
        {
          params: { path: { id: patientId } },
        },
      );
      if (!data) {
        throw extractApiError(error, response);
      }
      return data;
    },
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({
          queryKey: queryKeys.patientDetail(patientId),
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.patientsRoot,
        }),
      ]);
    },
  });
}

export function useTogglePlanPause(patientId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (paused: boolean) => {
      const { data, error, response } = await apiClient.POST(
        "/api/v1/patients/{id}/plan/pause",
        {
          params: { path: { id: patientId } },
          body: { paused },
        },
      );
      if (!data) {
        throw extractApiError(error, response);
      }
      return data;
    },
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({
          queryKey: queryKeys.patientDetail(patientId),
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.patientsRoot,
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.consultationsRoot,
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.escalationsRoot,
        }),
      ]);
    },
  });
}

export function useUpdatePatient(patientId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (body: UpdatePatientRequest) => {
      const { data, error, response } = await apiClient.PATCH(
        "/api/v1/patients/{id}",
        {
          params: { path: { id: patientId } },
          body,
        },
      );
      if (!data) {
        throw extractApiError(error, response);
      }
      return data;
    },
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({
          queryKey: queryKeys.patientDetail(patientId),
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.patientsRoot,
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.consultationsRoot,
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.escalationsRoot,
        }),
      ]);
    },
  });
}

export function useCompletePlan(patientId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async () => {
      const { data, error, response } = await apiClient.POST(
        "/api/v1/patients/{id}/plan/complete",
        {
          params: { path: { id: patientId } },
        },
      );
      if (!data) {
        throw extractApiError(error, response);
      }
      return data;
    },
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({
          queryKey: queryKeys.patientDetail(patientId),
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.planVersions(patientId),
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.patientsRoot,
        }),
      ]);
    },
  });
}

export function useProtocols(enabled = true) {
  return useQuery({
    queryKey: queryKeys.protocols,
    enabled,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await apiClient.GET(
        "/api/v1/protocols",
        { signal },
      );
      if (!data) {
        throw extractApiError(error, response);
      }
      return data;
    },
  });
}

export function useProtocolDetail(templateId: string | null) {
  return useQuery({
    queryKey: queryKeys.protocolDetail(templateId ?? ""),
    enabled: Boolean(templateId),
    queryFn: async ({ signal }) => {
      if (!templateId) {
        throw new Error("Protocol template id is required");
      }
      const { data, error, response } = await apiClient.GET(
        "/api/v1/protocols/{id}",
        {
          params: { path: { id: templateId } },
          signal,
        },
      );
      if (!data) {
        throw extractApiError(error, response);
      }
      return data;
    },
  });
}

export function usePlanVersions(patientId: string | undefined) {
  return useQuery({
    queryKey: queryKeys.planVersions(patientId ?? ""),
    enabled: Boolean(patientId),
    queryFn: async ({ signal }) => {
      if (!patientId) {
        throw new Error("Patient id is required");
      }
      const { data, error, response } = await apiClient.GET(
        "/api/v1/patients/{id}/plan/versions",
        {
          params: { path: { id: patientId } },
          signal,
        },
      );
      if (!data) {
        throw extractApiError(error, response);
      }
      return data;
    },
  });
}

export function useCreatePlanVersion(patientId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (body: CreatePlanVersionRequest) => {
      const { data, error, response } = await apiClient.POST(
        "/api/v1/patients/{id}/plan/versions",
        {
          params: { path: { id: patientId } },
          body,
        },
      );
      if (!data) {
        throw extractApiError(error, response);
      }
      return data;
    },
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({
          queryKey: queryKeys.planVersions(patientId),
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.patientDetail(patientId),
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.patientsRoot,
        }),
      ]);
    },
  });
}
