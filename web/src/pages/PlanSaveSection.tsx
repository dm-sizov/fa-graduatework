import { Save } from "lucide-react";

import {
  Alert,
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "../components/ui";
import { RU } from "../i18n/ru";

export interface PlanSaveSectionProps {
  changeNote: string;
  changeNoteError?: string;
  summaryErrors: ReadonlyArray<string>;
  submitError: string | null;
  savedNotice: string | null;
  isWithdrawn: boolean;
  isSaving: boolean;
  onChangeNote: (value: string) => void;
}

export function PlanSaveSection({
  changeNote,
  changeNoteError,
  summaryErrors,
  submitError,
  savedNotice,
  isWithdrawn,
  isSaving,
  onChangeNote,
}: PlanSaveSectionProps) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>{RU.planEditor.saveSectionTitle}</CardTitle>
      </CardHeader>
      <CardContent className="space-y-4">
        <div>
          <label
            htmlFor="plan-change-note"
            className="mb-1.5 block text-sm font-medium text-ink"
          >
            {RU.planEditor.changeNoteLabel}
          </label>
          <textarea
            id="plan-change-note"
            rows={3}
            maxLength={1000}
            required
            disabled={isWithdrawn}
            placeholder={RU.planEditor.changeNotePlaceholder}
            value={changeNote}
            onChange={(event) => onChangeNote(event.target.value)}
            className={`block w-full rounded-md border bg-surface px-3 py-2 text-sm text-ink placeholder:text-ink-muted focus:outline-none focus:ring-2 disabled:cursor-not-allowed disabled:bg-surface-subtle ${
              changeNoteError
                ? "border-clinical-urgent-border focus:border-clinical-urgent-text focus:ring-clinical-urgent-border/40"
                : "border-border-strong focus:border-accent focus:ring-accent/20"
            }`}
          />
          {changeNoteError ? (
            <p role="alert" className="mt-1.5 text-xs text-clinical-urgent-text">
              {changeNoteError}
            </p>
          ) : null}
        </div>

        {summaryErrors.length > 0 ? (
          <Alert variant="error" title={RU.planEditor.validationSummaryTitle}>
            <ul className="mt-1 list-disc space-y-0.5 pl-4 text-xs">
              {summaryErrors.map((err) => (
                <li key={err}>{err}</li>
              ))}
            </ul>
          </Alert>
        ) : null}

        {submitError ? <Alert variant="error">{submitError}</Alert> : null}

        {savedNotice ? <Alert variant="success">{savedNotice}</Alert> : null}

        <div className="flex justify-end">
          <Button
            type="submit"
            variant="primary"
            disabled={isWithdrawn}
            loading={isSaving}
          >
            {!isSaving ? (
              <Save className="h-4 w-4 shrink-0" aria-hidden="true" />
            ) : null}
            <span>
              {isSaving ? RU.planEditor.savingButton : RU.planEditor.saveButton}
            </span>
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}
