import { useEffect, useRef, useState } from "react";
import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

import { apiClient, extractApiError, type ApiError } from "../api/client";
import type { components } from "../api/schema";
import {
  queryKeys,
  type ConsultationFilterKey,
  type EscalationReason,
  type EscalationStatus,
} from "./queryKeys";

export type {
  ConsultationFilterKey,
  ConsultationStatus,
  EscalationReason,
  EscalationStatus,
} from "./queryKeys";
export type ConsultationSummary = components["schemas"]["ConsultationSummary"];
export type ConsultationListResponse =
  components["schemas"]["ConsultationListResponse"];
export type ConsultationDetailResponse =
  components["schemas"]["ConsultationDetailResponse"];
export type ConsultationMessageResponse =
  components["schemas"]["ConsultationMessageResponse"];
export type ConsultationAttachmentMeta =
  components["schemas"]["ConsultationAttachmentMeta"];
export type ConsultationSource =
  components["schemas"]["ConsultationSummary"]["source"];
export type ConsultationOutcome =
  components["schemas"]["CloseConsultationRequest"]["outcome"];
export type CloseConsultationRequest =
  components["schemas"]["CloseConsultationRequest"];
export type CreateDoctorConsultationRequest =
  components["schemas"]["CreateDoctorConsultationRequest"];
export type CreateConsultationResponse =
  components["schemas"]["CreateConsultationResponse"];
export type EscalationDetail = components["schemas"]["EscalationDetail"];
export type EscalationListResponse =
  components["schemas"]["EscalationListResponse"];
export type LlmArtifactResponse = components["schemas"]["LlmArtifactResponse"];
export type LlmArtifactQueuedResponse =
  components["schemas"]["LlmArtifactQueuedResponse"];
export type DailyAdherencePointResponse =
  components["schemas"]["DailyAdherencePointResponse"];
export type MetricsOverviewResponse =
  components["schemas"]["MetricsOverviewResponse"];

export function useConsultationsInfinite(
  filter: ConsultationFilterKey,
  patientId: string | null = null,
  limit = 50,
) {
  const normalizedPatientId =
    patientId && patientId.trim().length > 0 ? patientId.trim() : null;

  return useInfiniteQuery({
    queryKey: queryKeys.consultationsList(filter, normalizedPatientId),
    initialPageParam: null as string | null,
    refetchInterval: 10_000,
    queryFn: async ({ pageParam, signal }) => {
      const query: {
        status: ConsultationFilterKey;
        patient_id?: string;
        cursor?: string;
        limit: number;
      } = { status: filter, limit };

      if (normalizedPatientId !== null) {
        query.patient_id = normalizedPatientId;
      }
      if (pageParam !== null) {
        query.cursor = pageParam;
      }

      const { data, error, response } = await apiClient.GET(
        "/api/v1/consultations",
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

export interface CreateDoctorConsultationInput {
  patientId: string;
  body?: string | null;
  escalationId?: string | null;
}

export function useCreateDoctorConsultation() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      patientId,
      body,
      escalationId,
    }: CreateDoctorConsultationInput) => {
      const payload: CreateDoctorConsultationRequest = {};
      if (body !== undefined && body !== null && body.trim().length > 0) {
        payload.body = body.trim();
      }
      if (escalationId !== undefined && escalationId !== null) {
        payload.escalation_id = escalationId;
      }
      const { data, error, response } = await apiClient.POST(
        "/api/v1/patients/{id}/consultations",
        {
          params: { path: { id: patientId } },
          body: payload,
        },
      );
      if (!data) {
        throw extractApiError(error, response);
      }
      return data;
    },
    onSuccess: async (_data, variables) => {
      await Promise.all([
        queryClient.invalidateQueries({
          queryKey: queryKeys.consultationsRoot,
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.patientDetail(variables.patientId),
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.patientsRoot,
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.escalationsRoot,
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.metricsOverviewRoot,
        }),
      ]);
    },
  });
}

export function useConsultationDetail(id: string | null) {
  const activeIdRef = useRef<string | null>(id);
  const lastLoadedIdRef = useRef<string | null>(null);

  useEffect(() => {
    activeIdRef.current = id;
    if (lastLoadedIdRef.current !== id) {
      lastLoadedIdRef.current = null;
    }
  }, [id]);

  return useQuery({
    queryKey: queryKeys.consultationDetail(id ?? ""),
    enabled: Boolean(id),
    refetchInterval: 10_000,
    queryFn: async ({ signal }) => {
      if (!id) {
        throw new Error("Consultation id is required");
      }
      const isPoll = lastLoadedIdRef.current === id;
      const { data, error, response } = await apiClient.GET(
        "/api/v1/consultations/{id}",
        {
          params: isPoll
            ? { path: { id }, query: { poll: true } }
            : { path: { id } },
          signal,
        },
      );
      if (!data) {
        throw extractApiError(error, response);
      }
      if (activeIdRef.current === id) {
        lastLoadedIdRef.current = id;
      }
      return data;
    },
  });
}

export function useSendConsultationMessage(consultationId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (body: string) => {
      const { data, error, response } = await apiClient.POST(
        "/api/v1/consultations/{id}/messages",
        {
          params: { path: { id: consultationId } },
          body: { body },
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
          queryKey: queryKeys.consultationDetail(consultationId),
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.consultationsRoot,
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.metricsOverviewRoot,
        }),
      ]);
    },
  });
}

export function useCloseConsultation(consultationId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (payload: CloseConsultationRequest) => {
      const { data, error, response } = await apiClient.POST(
        "/api/v1/consultations/{id}/close",
        {
          params: { path: { id: consultationId } },
          body: payload,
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
          queryKey: queryKeys.consultationDetail(consultationId),
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.consultationsRoot,
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.metricsOverviewRoot,
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.patientsRoot,
        }),
      ]);
    },
  });
}

export function useEscalationsInfinite(
  status: EscalationStatus,
  reason: EscalationReason | "all",
  patientId: string | null = null,
  limit = 20,
) {
  const normalizedPatientId =
    patientId && patientId.trim().length > 0 ? patientId.trim() : null;

  return useInfiniteQuery({
    queryKey: queryKeys.escalationsList(status, reason, normalizedPatientId),
    initialPageParam: null as string | null,
    refetchInterval: 10_000,
    queryFn: async ({ pageParam, signal }) => {
      const query: {
        status: EscalationStatus;
        reason?: EscalationReason;
        patient_id?: string;
        cursor?: string;
        limit: number;
      } = { status, limit };

      if (reason !== "all") {
        query.reason = reason;
      }
      if (normalizedPatientId !== null) {
        query.patient_id = normalizedPatientId;
      }
      if (pageParam !== null) {
        query.cursor = pageParam;
      }

      const { data, error, response } = await apiClient.GET(
        "/api/v1/escalations",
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

export function useAckEscalation() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (escalationId: string) => {
      const { data, error, response } = await apiClient.POST(
        "/api/v1/escalations/{id}/ack",
        {
          params: { path: { id: escalationId } },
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
          queryKey: queryKeys.escalationsRoot,
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.metricsOverviewRoot,
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.patientsRoot,
        }),
      ]);
    },
  });
}

export function useCloseEscalation() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (escalationId: string) => {
      const { data, error, response } = await apiClient.POST(
        "/api/v1/escalations/{id}/close",
        {
          params: { path: { id: escalationId } },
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
          queryKey: queryKeys.escalationsRoot,
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.metricsOverviewRoot,
        }),
        queryClient.invalidateQueries({
          queryKey: queryKeys.patientsRoot,
        }),
      ]);
    },
  });
}

export function useMetricsOverview(days: number) {
  return useQuery({
    queryKey: queryKeys.metricsOverview(days),
    queryFn: async ({ signal }) => {
      const { data, error, response } = await apiClient.GET(
        "/api/v1/metrics/overview",
        {
          params: { query: { days } },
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

export function useRequestLlmDraft() {
  return useMutation({
    mutationFn: async (consultationId: string) => {
      const { data, error, response } = await apiClient.POST(
        "/api/v1/consultations/{id}/llm-draft",
        {
          params: { path: { id: consultationId } },
        },
      );
      if (!data) {
        throw extractApiError(error, response);
      }
      return data;
    },
  });
}

export function useRequestLlmSummary() {
  return useMutation({
    mutationFn: async (patientId: string) => {
      const { data, error, response } = await apiClient.POST(
        "/api/v1/patients/{id}/llm-summary",
        {
          params: { path: { id: patientId } },
        },
      );
      if (!data) {
        throw extractApiError(error, response);
      }
      return data;
    },
  });
}

export interface LlmArtifactPollingOptions {
  artifactId: string | null;
  intervalMs?: number;
  maxAttempts?: number;
}

export interface LlmArtifactPollingResult {
  artifact: LlmArtifactResponse | null;
  isPolling: boolean;
  isTimeout: boolean;
  error: ApiError | Error | null;
}

export function useLlmArtifactPolling({
  artifactId,
  intervalMs = 1500,
  maxAttempts = 40,
}: LlmArtifactPollingOptions): LlmArtifactPollingResult {
  const [rawArtifact, setRawArtifact] = useState<LlmArtifactResponse | null>(
    null,
  );
  const [isPolling, setIsPolling] = useState(false);
  const [isTimeout, setIsTimeout] = useState(false);
  const [error, setError] = useState<ApiError | Error | null>(null);

  // Счётчик эпохи защищает от запоздалых ответов при переключении пациента/консультации или размонтировании.
  const epochRef = useRef(0);

  useEffect(() => {
    const epoch = ++epochRef.current;

    if (!artifactId) {
      setRawArtifact(null);
      setIsPolling(false);
      setIsTimeout(false);
      setError(null);
      return;
    }

    let timerId: number | null = null;
    let activeController: AbortController | null = null;
    let attempts = 0;

    setRawArtifact(null);
    setIsPolling(true);
    setIsTimeout(false);
    setError(null);

    const pollOnce = async () => {
      if (epochRef.current !== epoch) {
        return;
      }

      attempts += 1;
      activeController?.abort();
      const controller = new AbortController();
      activeController = controller;

      try {
        const { data, error: apiErr, response } = await apiClient.GET(
          "/api/v1/llm-artifacts/{artifact_id}",
          {
            params: { path: { artifact_id: artifactId } },
            signal: controller.signal,
          },
        );

        if (epochRef.current !== epoch) {
          return;
        }

        if (!data) {
          setError(extractApiError(apiErr, response));
          setIsPolling(false);
          return;
        }

        setRawArtifact(data);

        if (data.status !== "pending") {
          setIsPolling(false);
          return;
        }

        if (attempts >= maxAttempts) {
          setIsTimeout(true);
          setIsPolling(false);
          return;
        }

        timerId = window.setTimeout(() => {
          timerId = null;
          void pollOnce();
        }, intervalMs);
      } catch (err) {
        if (epochRef.current !== epoch || controller.signal.aborted) {
          return;
        }
        setError(err instanceof Error ? err : new Error("Polling failed"));
        setIsPolling(false);
      }
    };

    void pollOnce();

    return () => {
      epochRef.current += 1;
      activeController?.abort();
      if (timerId !== null) {
        window.clearTimeout(timerId);
      }
    };
  }, [artifactId, intervalMs, maxAttempts]);

  const artifact =
    rawArtifact && rawArtifact.id === artifactId ? rawArtifact : null;

  return {
    artifact,
    isPolling,
    isTimeout,
    error,
  };
}
