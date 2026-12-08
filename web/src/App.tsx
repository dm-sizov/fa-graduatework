import { Suspense, lazy, useState, type ReactNode } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";

import { AuthProvider, useAuth } from "./api/auth";
import { Layout } from "./components/Layout";
import { RU } from "./i18n/ru";
import { SettingsModal } from "./pages/SettingsModal";

const LoginPage = lazy(() =>
  import("./pages/LoginPage").then((m) => ({ default: m.LoginPage })),
);
const PatientsPage = lazy(() =>
  import("./pages/PatientsPage").then((m) => ({ default: m.PatientsPage })),
);
const PatientDetailPage = lazy(() =>
  import("./pages/PatientDetailPage").then((m) => ({
    default: m.PatientDetailPage,
  })),
);
const PlanEditorPage = lazy(() =>
  import("./pages/PlanEditorPage").then((m) => ({
    default: m.PlanEditorPage,
  })),
);
const ConsultationsPage = lazy(() =>
  import("./pages/ConsultationsPage").then((m) => ({
    default: m.ConsultationsPage,
  })),
);
const EscalationsPage = lazy(() =>
  import("./pages/EscalationsPage").then((m) => ({
    default: m.EscalationsPage,
  })),
);
const DashboardPage = lazy(() =>
  import("./pages/DashboardPage").then((m) => ({ default: m.DashboardPage })),
);

function createAppQueryClient(retry: boolean | number = 1): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        retry,
        refetchOnWindowFocus: false,
        staleTime: 30_000,
      },
    },
  });
}

function RouteFallback() {
  return (
    <div className="flex min-h-[40vh] items-center justify-center px-4 text-sm text-ink-secondary">
      <div className="flex items-center gap-2.5">
        <Loader2
          className="h-4 w-4 animate-spin text-accent"
          aria-hidden="true"
        />
        <span>{RU.common.loading}</span>
      </div>
    </div>
  );
}

function withRouteSuspense(element: ReactNode) {
  return <Suspense fallback={<RouteFallback />}>{element}</Suspense>;
}

function ProtectedLayoutShell() {
  const { status } = useAuth();
  const [settingsOpen, setSettingsOpen] = useState(false);

  if (status === "loading") {
    return (
      <div className="flex min-h-dvh items-center justify-center bg-canvas px-4 text-sm text-ink-secondary">
        <div className="flex items-center gap-2.5">
          <Loader2
            className="h-4 w-4 animate-spin text-accent"
            aria-hidden="true"
          />
          <span>{RU.app.loadingSession}</span>
        </div>
      </div>
    );
  }

  if (status !== "authenticated") {
    return <Navigate to="/login" replace />;
  }

  return (
    <>
      <Layout onOpenSettings={() => setSettingsOpen(true)} />
      <SettingsModal
        open={settingsOpen}
        onClose={() => setSettingsOpen(false)}
      />
    </>
  );
}

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/login" element={withRouteSuspense(<LoginPage />)} />
      <Route path="/" element={<ProtectedLayoutShell />}>
        <Route index element={<Navigate to="/patients" replace />} />
        <Route path="patients" element={withRouteSuspense(<PatientsPage />)} />
        <Route
          path="patients/:id"
          element={withRouteSuspense(<PatientDetailPage />)}
        />
        <Route
          path="patients/:id/plan"
          element={withRouteSuspense(<PlanEditorPage />)}
        />
        <Route
          path="consultations"
          element={withRouteSuspense(<ConsultationsPage />)}
        />
        <Route
          path="consultations/:consultationId"
          element={withRouteSuspense(<ConsultationsPage />)}
        />
        <Route
          path="escalations"
          element={withRouteSuspense(<EscalationsPage />)}
        />
        <Route
          path="dashboard"
          element={withRouteSuspense(<DashboardPage />)}
        />
      </Route>
      <Route path="*" element={<Navigate to="/patients" replace />} />
    </Routes>
  );
}

export default function App() {
  const [queryClient] = useState(() => createAppQueryClient());

  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter
        future={{ v7_startTransition: true, v7_relativeSplatPath: true }}
      >
        <AuthProvider>
          <AppRoutes />
        </AuthProvider>
      </BrowserRouter>
    </QueryClientProvider>
  );
}
