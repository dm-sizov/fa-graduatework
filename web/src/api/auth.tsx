import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useQueryClient } from "@tanstack/react-query";

import { RU } from "../i18n/ru";
import {
  apiClient,
  clearCsrfToken,
  extractApiError,
  setCsrfToken,
  setUnauthorizedHandler,
  type DoctorResponse,
  type MeResponse,
} from "./client";

export type AuthDoctor = DoctorResponse & {
  global_llm_enabled: boolean;
};

export type AuthStatus = "loading" | "authenticated" | "unauthenticated";

export interface AuthContextValue {
  status: AuthStatus;
  doctor: AuthDoctor | null;
  sessionError: string | null;
  login: (email: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  updateDoctor: (doctor: DoctorResponse) => void;
  refreshMe: () => Promise<void>;
  retrySession: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

function meToDoctor(me: MeResponse): AuthDoctor {
  return {
    id: me.id,
    name: me.name,
    email: me.email,
    telegram_bound: me.telegram_bound,
    llm_enabled: me.llm_enabled,
    global_llm_enabled: me.global_llm_enabled,
  };
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [status, setStatus] = useState<AuthStatus>("loading");
  const [doctor, setDoctor] = useState<AuthDoctor | null>(null);
  const [sessionError, setSessionError] = useState<string | null>(null);
  const mountedRef = useRef(true);
  // Монотонный счётчик эпохи отсекает устаревшие ответы при параллельных переходах сессии.
  const authEpochRef = useRef(0);
  const lastDoctorIdRef = useRef<string | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const restoreSession = useCallback(
    async (isCancelled?: () => boolean) => {
      const epoch = ++authEpochRef.current;
      setStatus("loading");
      try {
        const { data, response } = await apiClient.GET("/api/v1/auth/me");
        if (
          isCancelled?.() ||
          !mountedRef.current ||
          epoch !== authEpochRef.current
        ) {
          return;
        }

        if (data) {
          if (
            lastDoctorIdRef.current !== null &&
            lastDoctorIdRef.current !== data.id
          ) {
            queryClient.clear();
          }
          lastDoctorIdRef.current = data.id;
          setCsrfToken(data.csrf_token);
          setDoctor(meToDoctor(data));
          setSessionError(null);
          setStatus("authenticated");
          return;
        }

        clearCsrfToken();
        queryClient.clear();
        lastDoctorIdRef.current = null;
        setDoctor(null);
        setSessionError(
          response.status === 401 ? null : RU.login.sessionCheckFailed,
        );
        setStatus("unauthenticated");
      } catch {
        if (
          isCancelled?.() ||
          !mountedRef.current ||
          epoch !== authEpochRef.current
        ) {
          return;
        }

        clearCsrfToken();
        queryClient.clear();
        lastDoctorIdRef.current = null;
        setDoctor(null);
        setSessionError(RU.login.sessionCheckFailed);
        setStatus("unauthenticated");
      }
    },
    [queryClient],
  );

  useEffect(() => {
    let active = true;
    void restoreSession(() => !active);
    return () => {
      active = false;
    };
  }, [restoreSession]);

  useEffect(() => {
    setUnauthorizedHandler(() => {
      authEpochRef.current += 1;
      lastDoctorIdRef.current = null;
      queryClient.clear();
      setDoctor(null);
      setSessionError(null);
      setStatus("unauthenticated");
    });

    return () => {
      setUnauthorizedHandler(null);
    };
  }, [queryClient]);

  const login = useCallback(
    async (email: string, password: string) => {
      const epoch = ++authEpochRef.current;
      try {
        const { data, error, response } = await apiClient.POST(
          "/api/v1/auth/login",
          {
            body: { email, password },
          },
        );

        if (epoch !== authEpochRef.current || !mountedRef.current) {
          return;
        }

        if (!data) {
          setStatus((prev) => (prev === "loading" ? "unauthenticated" : prev));
          throw extractApiError(error, response);
        }

        // Очищаем кэш запросов при входе, чтобы данные предыдущего врача не пересекались с новой сессией.
        queryClient.clear();
        setCsrfToken(data.csrf_token);

        let nextDoctor: AuthDoctor = {
          ...data.doctor,
          global_llm_enabled: false,
        };

        try {
          const meRes = await apiClient.GET("/api/v1/auth/me");
          if (epoch !== authEpochRef.current || !mountedRef.current) {
            return;
          }
          if (meRes.data) {
            setCsrfToken(meRes.data.csrf_token);
            nextDoctor = meToDoctor(meRes.data);
          }
        } catch {
          if (epoch !== authEpochRef.current || !mountedRef.current) {
            return;
          }
        }

        lastDoctorIdRef.current = nextDoctor.id;
        setDoctor(nextDoctor);
        setSessionError(null);
        setStatus("authenticated");
      } catch (err) {
        if (epoch === authEpochRef.current && mountedRef.current) {
          setStatus((prev) => (prev === "loading" ? "unauthenticated" : prev));
        }
        throw err;
      }
    },
    [queryClient],
  );

  const logout = useCallback(async () => {
    const epoch = ++authEpochRef.current;
    try {
      await apiClient.POST("/api/v1/auth/logout");
    } catch {
      // Даже при сбое сети локальное состояние и кэш должны быть очищены.
    } finally {
      if (epoch === authEpochRef.current) {
        lastDoctorIdRef.current = null;
        clearCsrfToken();
        queryClient.clear();
        if (mountedRef.current) {
          setDoctor(null);
          setSessionError(null);
          setStatus("unauthenticated");
        }
      }
    }
  }, [queryClient]);

  const updateDoctor = useCallback((next: DoctorResponse) => {
    setDoctor((prev) => {
      if (prev === null || prev.id !== next.id) {
        return prev;
      }
      return {
        ...next,
        global_llm_enabled: prev.global_llm_enabled,
      };
    });
  }, []);

  const refreshMe = useCallback(async () => {
    try {
      const { data } = await apiClient.GET("/api/v1/auth/me");
      if (!mountedRef.current || !data) {
        return;
      }
      setCsrfToken(data.csrf_token);
      setDoctor(meToDoctor(data));
    } catch {
      // Фоновое обновление статуса не сбрасывает текущую сессию при сбое сети.
    }
  }, []);

  const retrySession = useCallback(async () => {
    await restoreSession();
  }, [restoreSession]);

  const value = useMemo<AuthContextValue>(
    () => ({
      status,
      doctor,
      sessionError,
      login,
      logout,
      updateDoctor,
      refreshMe,
      retrySession,
    }),
    [
      status,
      doctor,
      sessionError,
      login,
      logout,
      updateDoctor,
      refreshMe,
      retrySession,
    ],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (ctx === null) {
    throw new Error("useAuth must be used within AuthProvider");
  }
  return ctx;
}
