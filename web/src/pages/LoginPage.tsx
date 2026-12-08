import { useState, type FormEvent } from "react";
import { Navigate } from "react-router-dom";
import { Stethoscope } from "lucide-react";

import { useAuth } from "../api/auth";
import { isApiError } from "../api/client";
import { Alert, Button, Card, CardContent, Input } from "../components/ui";
import { RU, formatRateLimitMessage } from "../i18n/ru";

function mapLoginError(error: unknown): string {
  if (!isApiError(error)) {
    return RU.login.errorUnavailable;
  }
  if (error.status === 401) {
    return RU.login.errorInvalidCredentials;
  }
  if (error.status === 429) {
    return formatRateLimitMessage(error.retryAfterSeconds ?? 60);
  }
  if (error.status === 422) {
    return RU.login.errorValidation;
  }
  return RU.login.errorUnavailable;
}

export function LoginPage() {
  const { status, login, sessionError } = useAuth();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [emailError, setEmailError] = useState<string | null>(null);
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  if (status === "authenticated") {
    return <Navigate to="/patients" replace />;
  }

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitting) {
      return;
    }

    const cleanEmail = email.trim();
    const nextEmailError =
      cleanEmail.length === 0 || !cleanEmail.includes("@")
        ? RU.login.errorEmailRequired
        : null;
    const nextPasswordError =
      password.length === 0 ? RU.login.errorPasswordRequired : null;

    setEmailError(nextEmailError);
    setPasswordError(nextPasswordError);

    if (nextEmailError !== null || nextPasswordError !== null) {
      return;
    }

    setErrorMessage(null);
    setSubmitting(true);

    try {
      await login(cleanEmail, password);
    } catch (error) {
      setErrorMessage(mapLoginError(error));
    } finally {
      setSubmitting(false);
    }
  };

  const bannerError = errorMessage ?? sessionError;

  return (
    <div className="flex min-h-dvh flex-col items-center justify-center bg-canvas px-4 py-10">
      <div className="w-full max-w-[400px] space-y-6">
        <div className="flex flex-col items-center text-center">
          <div className="flex h-10 w-10 items-center justify-center rounded-lg border border-accent-border bg-accent-soft text-accent">
            <Stethoscope className="h-5 w-5" aria-hidden="true" />
          </div>
          <h1 className="mt-4 text-xl font-semibold tracking-tight text-ink">
            {RU.login.heading}
          </h1>
          <p className="mt-1 text-sm text-ink-secondary">
            {RU.login.subheading}
          </p>
        </div>

        <Card>
          <CardContent className="p-6">
            <form
              onSubmit={(event) => void handleSubmit(event)}
              noValidate
              className="space-y-4"
            >
              {bannerError ? (
                <Alert variant="error">{bannerError}</Alert>
              ) : null}

              <Input
                type="email"
                name="email"
                autoComplete="username"
                label={RU.login.emailLabel}
                placeholder={RU.login.emailPlaceholder}
                value={email}
                onChange={(event) => {
                  setEmail(event.target.value);
                  if (emailError !== null) {
                    setEmailError(null);
                  }
                }}
                error={emailError ?? undefined}
                disabled={submitting}
              />

              <Input
                type="password"
                name="password"
                autoComplete="current-password"
                label={RU.login.passwordLabel}
                placeholder={RU.login.passwordPlaceholder}
                value={password}
                onChange={(event) => {
                  setPassword(event.target.value);
                  if (passwordError !== null) {
                    setPasswordError(null);
                  }
                }}
                error={passwordError ?? undefined}
                disabled={submitting}
              />

              <Button type="submit" className="w-full" loading={submitting}>
                {submitting ? RU.login.submitting : RU.login.submit}
              </Button>
            </form>
          </CardContent>
        </Card>

        <p className="text-center text-xs leading-relaxed text-ink-muted">
          {RU.app.disclaimer}
        </p>
      </div>
    </div>
  );
}
