import { useEffect, useRef, useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  BarChart3,
  LogOut,
  Menu,
  MessageSquare,
  Settings,
  Stethoscope,
  Users,
  X,
  type LucideIcon,
} from "lucide-react";

import { useAuth } from "../api/auth";
import { apiClient, extractApiError } from "../api/client";
import { RU } from "../i18n/ru";
import { Badge, type BadgeVariant } from "./ui";
import {
  lockBodyScroll,
  registerEscapeHandler,
  registerFocusTrap,
} from "./ui/overlay";

export interface LayoutProps {
  onOpenSettings: () => void;
}

interface NavItem {
  to: string;
  label: string;
  Icon: LucideIcon;
  badgeCount?: number;
  badgeVariant?: BadgeVariant;
}

function resolvePageTitle(pathname: string): string {
  if (pathname === "/patients") {
    return RU.routes.patients.title;
  }
  if (pathname.startsWith("/patients/") && pathname.endsWith("/plan")) {
    return RU.routes.planEditor.title;
  }
  if (pathname.startsWith("/patients/")) {
    return RU.routes.patientDetail.title;
  }
  if (pathname.startsWith("/consultations")) {
    return RU.routes.consultations.title;
  }
  if (pathname.startsWith("/escalations")) {
    return RU.routes.escalations.title;
  }
  if (pathname.startsWith("/dashboard")) {
    return RU.routes.dashboard.title;
  }
  return RU.app.title;
}

export function Layout({ onOpenSettings }: LayoutProps) {
  const { status, doctor, logout } = useAuth();
  const location = useLocation();
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [loggingOut, setLoggingOut] = useState(false);
  const menuButtonRef = useRef<HTMLButtonElement | null>(null);
  const mobileDrawerRef = useRef<HTMLElement | null>(null);

  const overviewQuery = useQuery({
    queryKey: ["metrics", "overview", 30],
    queryFn: async ({ signal }) => {
      const { data, error, response } = await apiClient.GET(
        "/api/v1/metrics/overview",
        { params: { query: { days: 30 } }, signal },
      );
      if (!data) {
        throw extractApiError(error, response);
      }
      return data;
    },
    refetchInterval: 10_000,
    retry: 1,
    enabled: status === "authenticated",
  });

  useEffect(() => {
    if (!mobileNavOpen) {
      return;
    }

    const menuButton = menuButtonRef.current;
    const unlockScroll = lockBodyScroll();
    const unregisterEscape = registerEscapeHandler(() =>
      setMobileNavOpen(false),
    );
    const unregisterFocusTrap = registerFocusTrap(
      () => mobileDrawerRef.current,
    );
    mobileDrawerRef.current?.focus();

    return () => {
      unregisterFocusTrap();
      unregisterEscape();
      unlockScroll();
      if (menuButton && menuButton.isConnected) {
        menuButton.focus();
      }
    };
  }, [mobileNavOpen]);

  useEffect(() => {
    if (!mobileNavOpen || typeof window.matchMedia !== "function") {
      return;
    }

    // Закрываем мобильное меню при расширении окна до десктопа, чтобы не осталась блокировка прокрутки.
    const mediaQuery = window.matchMedia("(min-width: 1024px)");
    if (mediaQuery.matches) {
      setMobileNavOpen(false);
      return;
    }

    const handleChange = (event: MediaQueryListEvent) => {
      if (event.matches) {
        setMobileNavOpen(false);
      }
    };

    mediaQuery.addEventListener("change", handleChange);
    return () => {
      mediaQuery.removeEventListener("change", handleChange);
    };
  }, [mobileNavOpen]);

  const openEscalations = overviewQuery.isError
    ? 0
    : (overviewQuery.data?.open_escalations ?? 0);
  const openConsultations = overviewQuery.isError
    ? 0
    : (overviewQuery.data?.open_consultations ?? 0);

  const navItems: NavItem[] = [
    {
      to: "/patients",
      label: RU.nav.patients,
      Icon: Users,
    },
    {
      to: "/consultations",
      label: RU.nav.consultations,
      Icon: MessageSquare,
      badgeCount: openConsultations,
      badgeVariant: "watch",
    },
    {
      to: "/escalations",
      label: RU.nav.escalations,
      Icon: AlertTriangle,
      badgeCount: openEscalations,
      badgeVariant: "urgent",
    },
    {
      to: "/dashboard",
      label: RU.nav.dashboard,
      Icon: BarChart3,
    },
  ];

  const handleLogout = async () => {
    setLoggingOut(true);
    try {
      await logout();
    } finally {
      setLoggingOut(false);
    }
  };

  const handleOpenSettings = () => {
    setMobileNavOpen(false);
    onOpenSettings();
  };

  const renderSidebarBody = (onNavigate?: () => void) => (
    <>
      <div className="flex h-14 items-center justify-between gap-3 border-b border-border px-4">
        <div className="flex min-w-0 items-center gap-2.5">
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md border border-accent-border bg-accent-soft text-accent">
            <Stethoscope className="h-4 w-4" aria-hidden="true" />
          </div>
          <div className="min-w-0">
            <p className="truncate text-sm font-semibold leading-tight text-ink">
              {RU.app.title}
            </p>
            <p className="truncate text-xs leading-tight text-ink-muted">
              {RU.app.subtitle}
            </p>
          </div>
        </div>
        {onNavigate ? (
          <button
            type="button"
            onClick={onNavigate}
            aria-label={RU.nav.closeMenu}
            className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-md text-ink-secondary transition-colors hover:bg-surface-subtle hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-1"
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        ) : null}
      </div>

      <nav aria-label={RU.nav.ariaLabel} className="flex-1 space-y-1 p-3">
        {navItems.map(({ to, label, Icon, badgeCount, badgeVariant }) => (
          <NavLink
            key={to}
            to={to}
            onClick={onNavigate}
            className={({ isActive }) =>
              `flex items-center justify-between gap-2 rounded-md border px-3 py-2 text-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-1 ${
                isActive
                  ? "border-accent-border bg-accent-soft font-medium text-accent"
                  : "border-transparent text-ink-secondary hover:bg-surface-subtle hover:text-ink"
              }`
            }
          >
            <span className="flex min-w-0 items-center gap-2.5">
              <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
              <span className="truncate">{label}</span>
            </span>
            {badgeCount !== undefined && badgeCount > 0 && badgeVariant ? (
              <Badge variant={badgeVariant} className="shrink-0">
                {badgeCount}
              </Badge>
            ) : null}
          </NavLink>
        ))}
      </nav>

      <div className="space-y-2 border-t border-border p-3">
        {doctor ? (
          <div className="rounded-md border border-border bg-canvas px-3 py-2.5">
            <p className="truncate text-sm font-medium text-ink">
              {doctor.name}
            </p>
            <p className="truncate text-xs text-ink-secondary">{doctor.email}</p>
            <div className="mt-2 flex items-center gap-1.5 text-xs text-ink-secondary">
              <span
                className={`h-1.5 w-1.5 shrink-0 rounded-full ${
                  doctor.telegram_bound
                    ? "bg-clinical-ok-text"
                    : "bg-ink-muted"
                }`}
                aria-hidden="true"
              />
              <span className="truncate text-ink-secondary">
                {doctor.telegram_bound
                  ? RU.settings.telegramBound
                  : RU.settings.telegramUnbound}
              </span>
            </div>
          </div>
        ) : null}

        <div className="space-y-1">
          <button
            type="button"
            onClick={handleOpenSettings}
            className="flex w-full items-center gap-2.5 rounded-md px-3 py-2 text-sm text-ink-secondary transition-colors hover:bg-surface-subtle hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-1"
          >
            <Settings className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{RU.nav.settings}</span>
          </button>

          <button
            type="button"
            onClick={() => void handleLogout()}
            disabled={loggingOut}
            className="flex w-full items-center gap-2.5 rounded-md px-3 py-2 text-sm text-ink-secondary transition-colors hover:bg-surface-subtle hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-1 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <LogOut className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{loggingOut ? RU.nav.loggingOut : RU.nav.logout}</span>
          </button>
        </div>
      </div>
    </>
  );

  const pageTitle = resolvePageTitle(location.pathname);

  return (
    <div className="min-h-dvh w-full max-w-full overflow-x-clip bg-canvas text-ink">
      <aside className="hidden border-r border-border bg-surface lg:fixed lg:inset-y-0 lg:flex lg:w-64 lg:flex-col">
        {renderSidebarBody()}
      </aside>

      {mobileNavOpen ? (
        <div
          className="fixed inset-0 z-40 flex bg-ink/40 lg:hidden"
          onClick={() => setMobileNavOpen(false)}
        >
          <aside
            ref={mobileDrawerRef}
            tabIndex={-1}
            role="dialog"
            aria-modal="true"
            aria-label={RU.nav.ariaLabel}
            className="flex h-full w-72 max-w-[85vw] flex-col border-r border-border bg-surface shadow-modal focus:outline-none"
            onClick={(event) => event.stopPropagation()}
          >
            {renderSidebarBody(() => setMobileNavOpen(false))}
          </aside>
        </div>
      ) : null}

      <div className="flex min-h-dvh w-full min-w-0 max-w-full flex-col bg-canvas lg:pl-64">
        <header className="sticky top-0 z-30 border-b border-border bg-surface">
          <div className="flex flex-col md:h-14 md:flex-row md:items-center md:justify-between md:gap-4 md:px-6">
            <div className="flex h-14 min-w-0 items-center gap-3 px-4 sm:px-6 md:h-auto md:px-0">
              <button
                ref={menuButtonRef}
                type="button"
                onClick={() => setMobileNavOpen(true)}
                aria-label={RU.nav.openMenu}
                aria-expanded={mobileNavOpen}
                className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-md border border-border text-ink-secondary transition-colors hover:bg-surface-subtle hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-1 lg:hidden"
              >
                <Menu className="h-4 w-4" aria-hidden="true" />
              </button>
              <span className="truncate text-sm font-semibold text-ink lg:hidden">
                {pageTitle}
              </span>
            </div>

            <div className="border-t border-border bg-surface-subtle px-4 py-1.5 text-center text-xs text-ink-secondary md:shrink-0 md:rounded-md md:border md:px-2.5 md:py-1 md:text-left">
              {RU.app.disclaimer}
            </div>
          </div>
        </header>

        <main className="mx-auto w-full min-w-0 max-w-7xl flex-1 px-4 py-6 sm:px-6">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
