import { Fragment, useState } from "react";
import {
  ChevronDown,
  ChevronUp,
  ClipboardList,
  ShieldAlert,
} from "lucide-react";

import {
  EmptyState,
  ErrorState,
  LoadingState,
} from "../components/clinical/StateViews";
import {
  Badge,
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeaderCell,
  TableRow,
} from "../components/ui";
import type {
  CheckinBriefResponse,
  TriageSessionDetail,
} from "../hooks/usePatients";
import { RU } from "../i18n/ru";
import {
  formatDateTime,
  getTriageBadge,
  getTriageReasonLabel,
  getTriageTriggerLabel,
  mapDomainErrorMessage,
} from "../lib/clinical";

export interface PatientHistorySectionsProps {
  recentCheckins: ReadonlyArray<CheckinBriefResponse>;
  triageItems: ReadonlyArray<TriageSessionDetail>;
  triageFallbackCount: number;
  isTriageLoading: boolean;
  isTriageError: boolean;
  triageError: unknown;
  hasNextTriagePage: boolean;
  isFetchingNextTriagePage: boolean;
  onRetryTriage: () => void;
  onFetchNextTriagePage: () => void;
}

export function PatientHistorySections({
  recentCheckins,
  triageItems,
  triageFallbackCount,
  isTriageLoading,
  isTriageError,
  triageError,
  hasNextTriagePage,
  isFetchingNextTriagePage,
  onRetryTriage,
  onFetchNextTriagePage,
}: PatientHistorySectionsProps) {
  const [expandedCheckinIds, setExpandedCheckinIds] = useState<Set<string>>(
    () => new Set(),
  );

  const toggleCheckinExpanded = (checkinId: string) => {
    setExpandedCheckinIds((prev) => {
      const next = new Set(prev);
      if (next.has(checkinId)) {
        next.delete(checkinId);
      } else {
        next.add(checkinId);
      }
      return next;
    });
  };

  return (
    <>
      <Card>
        <CardHeader>
          <CardTitle>{RU.patientDetail.checkinsTitle}</CardTitle>
        </CardHeader>
        <CardContent>
          {recentCheckins.length === 0 ? (
            <EmptyState
              icon={ClipboardList}
              title={RU.patientDetail.checkinsEmptyTitle}
              description={RU.patientDetail.checkinsEmptyDescription}
            />
          ) : (
            <Table>
              <TableHead>
                <TableRow>
                  <TableHeaderCell>
                    {RU.patientDetail.colCheckinDate}
                  </TableHeaderCell>
                  <TableHeaderCell>
                    {RU.patientDetail.colCheckinDef}
                  </TableHeaderCell>
                  <TableHeaderCell>
                    {RU.patientDetail.colCheckinAnswers}
                  </TableHeaderCell>
                  <TableHeaderCell className="text-right">
                    <span className="sr-only">{RU.patients.colActions}</span>
                  </TableHeaderCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {recentCheckins.map((checkin) => {
                  const answers = checkin.answers ?? [];
                  const isExpanded = expandedCheckinIds.has(checkin.id);
                  const surveyTitle =
                    checkin.checkin_title.trim().length > 0
                      ? checkin.checkin_title
                      : RU.patientDetail.checkinFallbackTitle;

                  return (
                    <Fragment key={checkin.id}>
                      <TableRow>
                        <TableCell className="whitespace-nowrap tabular-nums">
                          {formatDateTime(checkin.submitted_at)}
                        </TableCell>
                        <TableCell className="font-medium text-ink">
                          {surveyTitle}
                        </TableCell>
                        <TableCell className="tabular-nums">
                          {checkin.answer_count}
                        </TableCell>
                        <TableCell className="text-right">
                          {answers.length > 0 ? (
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              aria-expanded={isExpanded}
                              onClick={() => toggleCheckinExpanded(checkin.id)}
                            >
                              <span>
                                {isExpanded
                                  ? RU.patientDetail.checkinHideAnswers
                                  : RU.patientDetail.checkinShowAnswers}
                              </span>
                              {isExpanded ? (
                                <ChevronUp
                                  className="h-3.5 w-3.5 shrink-0"
                                  aria-hidden="true"
                                />
                              ) : (
                                <ChevronDown
                                  className="h-3.5 w-3.5 shrink-0"
                                  aria-hidden="true"
                                />
                              )}
                            </Button>
                          ) : (
                            <span className="text-xs text-ink-muted">
                              {RU.common.noData}
                            </span>
                          )}
                        </TableCell>
                      </TableRow>
                      {isExpanded ? (
                        <TableRow>
                          <TableCell
                            colSpan={4}
                            className="bg-canvas px-4 py-3"
                          >
                            {answers.length === 0 ? (
                              <p className="text-xs text-ink-muted">
                                {RU.patientDetail.checkinAnswersEmpty}
                              </p>
                            ) : (
                              <dl className="space-y-1.5 text-xs">
                                {answers.map((item) => (
                                  <div
                                    key={item.question_id}
                                    className="flex flex-col gap-0.5 sm:flex-row sm:items-baseline sm:gap-2"
                                  >
                                    <dt className="text-ink-secondary">
                                      {item.question_text.trim().replace(/:+$/, "")}:
                                    </dt>
                                    <dd className="font-medium text-ink">
                                      {item.answer_label}
                                    </dd>
                                  </div>
                                ))}
                              </dl>
                            )}
                          </TableCell>
                        </TableRow>
                      ) : null}
                    </Fragment>
                  );
                })}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>{RU.patientDetail.triageTitle}</CardTitle>
          <CardDescription>
            {RU.patientDetail.triageDescription}
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          {isTriageLoading && triageFallbackCount === 0 ? (
            <LoadingState />
          ) : isTriageError && triageFallbackCount === 0 ? (
            <ErrorState
              message={mapDomainErrorMessage(
                triageError,
                RU.patientDetail.triageLoadError,
              )}
              onRetry={onRetryTriage}
            />
          ) : triageItems.length === 0 ? (
            <EmptyState
              icon={ShieldAlert}
              title={RU.patientDetail.triageEmptyTitle}
              description={RU.patientDetail.triageEmptyDescription}
            />
          ) : (
            <>
              <Table>
                <TableHead>
                  <TableRow>
                    <TableHeaderCell>
                      {RU.patientDetail.colTriageDate}
                    </TableHeaderCell>
                    <TableHeaderCell>
                      {RU.patientDetail.colTriageLevel}
                    </TableHeaderCell>
                    <TableHeaderCell>
                      {RU.patientDetail.colTriageTrigger}
                    </TableHeaderCell>
                    <TableHeaderCell>
                      {RU.patientDetail.colTriageReason}
                    </TableHeaderCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {triageItems.map((entry) => {
                    const triageBadge = getTriageBadge(entry.level);
                    return (
                      <TableRow key={entry.id}>
                        <TableCell className="whitespace-nowrap tabular-nums">
                          {formatDateTime(entry.created_at)}
                        </TableCell>
                        <TableCell>
                          <Badge variant={triageBadge.variant}>
                            {triageBadge.label}
                          </Badge>
                        </TableCell>
                        <TableCell className="whitespace-nowrap text-xs text-ink-secondary">
                          {getTriageTriggerLabel(entry.trigger)}
                        </TableCell>
                        <TableCell className="max-w-md break-words text-sm text-ink">
                          {getTriageReasonLabel(entry.reason)}
                        </TableCell>
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>

              {hasNextTriagePage ? (
                <div className="flex justify-center">
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    loading={isFetchingNextTriagePage}
                    onClick={onFetchNextTriagePage}
                  >
                    {isFetchingNextTriagePage
                      ? RU.common.loadingMore
                      : RU.common.loadMore}
                  </Button>
                </div>
              ) : null}
            </>
          )}
        </CardContent>
      </Card>
    </>
  );
}
