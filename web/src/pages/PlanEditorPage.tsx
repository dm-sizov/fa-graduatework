import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { useParams } from "react-router-dom";

import { PageHeader } from "../components/clinical/PageHeader";
import { ErrorState, LoadingState } from "../components/clinical/StateViews";
import { Alert, Badge, Tabs, type TabItem } from "../components/ui";
import {
  useCreatePlanVersion,
  usePatientDetail,
  usePlanVersions,
  useProtocolDetail,
  useProtocols,
} from "../hooks/usePatients";
import { RU } from "../i18n/ru";
import { mapDomainErrorMessage } from "../lib/clinical";
import {
  addCardToDraft,
  addCheckinToDraft,
  addFaqToDraft,
  addMetricToDraft,
  addPlanItemToDraft,
  addRedFlagKeywordToDraft,
  buildTemplateSelectOptions,
  duplicatePlanItemInDraft,
  formatSavedPlanNotice,
  removeCardFromDraft,
  removeCheckinFromDraft,
  removeFaqFromDraft,
  removeMetricFromDraft,
  removePlanItemFromDraft,
  removeRedFlagKeywordFromDraft,
  updateCardInDraft,
  updateCheckinInDraft,
  updateFaqInDraft,
  updateMetricInDraft,
  updatePlanItemInDraft,
  updateRedFlagKeywordInDraft,
} from "../lib/planDraftHelpers";
import {
  createEmptyPlanDraft,
  draftToCreatePlanVersionRequest,
  extractReferencedKeys,
  planVersionToDraft,
  protocolSpecToDraft,
  validatePlanDraft,
  type PlanDraft,
} from "../lib/planMapper";
import { buildRuleDescriptions } from "../lib/planRuleSummary";
import { PlanCheckinsSection } from "./PlanCheckinsSection";
import { PlanItemsSection } from "./PlanItemsSection";
import { PlanMetricsAndFaqSection } from "./PlanMetricsAndFaqSection";
import { PlanSafetyAndCardsSection } from "./PlanSafetyAndCardsSection";
import { PlanSaveSection } from "./PlanSaveSection";
import { PlanTemplateSection } from "./PlanTemplateSection";
import { PlanTriageRulesSection } from "./PlanTriageRulesSection";
import { PlanVersionHistoryTab } from "./PlanVersionHistoryTab";

type PlanTabValue = "editor" | "history";

export function PlanEditorPage() {
  const { id } = useParams();
  const patientId = id ?? "";

  const detailQuery = usePatientDetail(id);
  const versionsQuery = usePlanVersions(id);
  const protocolsQuery = useProtocols();
  const createVersion = useCreatePlanVersion(patientId);

  const [activeTab, setActiveTab] = useState<PlanTabValue>("editor");
  const [draft, setDraft] = useState<PlanDraft>(() => createEmptyPlanDraft());
  const [selectedTemplateId, setSelectedTemplateId] = useState("");
  const [requestedTemplateId, setRequestedTemplateId] = useState<string | null>(
    null,
  );
  const [templateLoadNonce, setTemplateLoadNonce] = useState(0);
  const [isTemplateConfirmOpen, setIsTemplateConfirmOpen] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [summaryErrors, setSummaryErrors] = useState<string[]>([]);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [savedNotice, setSavedNotice] = useState<string | null>(null);
  const [isDirty, setIsDirty] = useState(false);

  const mountedRef = useRef(true);
  const activePatientIdRef = useRef(patientId);
  activePatientIdRef.current = patientId;
  const submitEpochRef = useRef(0);
  const initializedVersionIdRef = useRef<string | null>(null);
  const appliedTemplateNonceRef = useRef(0);

  const protocolDetailQuery = useProtocolDetail(requestedTemplateId);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    submitEpochRef.current += 1;
    initializedVersionIdRef.current = null;
    appliedTemplateNonceRef.current = 0;
    setDraft(createEmptyPlanDraft());
    setSelectedTemplateId("");
    setRequestedTemplateId(null);
    setTemplateLoadNonce(0);
    setIsTemplateConfirmOpen(false);
    setFieldErrors({});
    setSummaryErrors([]);
    setSubmitError(null);
    setSavedNotice(null);
    setIsDirty(false);
    setActiveTab("editor");
  }, [patientId]);

  const versions = versionsQuery.data?.items ?? [];
  const latestVersion = versions[0] ?? null;
  const activeTemplateId = detailQuery.data?.active_plan?.template_id ?? null;

  useEffect(() => {
    if (
      detailQuery.isLoading ||
      !latestVersion ||
      initializedVersionIdRef.current === latestVersion.id
    ) {
      return;
    }
    initializedVersionIdRef.current = latestVersion.id;
    setDraft(planVersionToDraft(latestVersion, activeTemplateId));
    setFieldErrors({});
    setSummaryErrors([]);
    setIsDirty(false);
  }, [latestVersion, activeTemplateId, detailQuery.isLoading]);

  useEffect(() => {
    const detail = protocolDetailQuery.data;
    if (
      !detail ||
      !requestedTemplateId ||
      detail.id !== requestedTemplateId ||
      templateLoadNonce === 0 ||
      appliedTemplateNonceRef.current === templateLoadNonce
    ) {
      return;
    }
    appliedTemplateNonceRef.current = templateLoadNonce;
    setDraft(protocolSpecToDraft(detail.body, detail.id));
    setFieldErrors({});
    setSummaryErrors([]);
    setSubmitError(null);
    setSavedNotice(null);
    setIsDirty(true);
  }, [protocolDetailQuery.data, requestedTemplateId, templateLoadNonce]);

  useEffect(() => {
    if (!isDirty) {
      return;
    }
    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => {
      window.removeEventListener("beforeunload", handleBeforeUnload);
    };
  }, [isDirty]);

  const referencedKeys = useMemo(
    () => extractReferencedKeys(draft.triageRules),
    [draft.triageRules],
  );
  const ruleDescriptions = useMemo(
    () => buildRuleDescriptions(draft.checkins, draft.metrics, draft.triageRules),
    [draft.checkins, draft.metrics, draft.triageRules],
  );

  const patient = detailQuery.data?.patient ?? null;
  const isWithdrawn = patient?.status === "withdrawn";
  const templateOptions = buildTemplateSelectOptions(protocolsQuery.data?.items);
  const tabs: ReadonlyArray<TabItem<PlanTabValue>> = [
    { value: "editor", label: RU.planEditor.tabEditor },
    {
      value: "history",
      label: RU.planEditor.tabHistory,
      count: versions.length,
    },
  ];

  const triggerTemplateLoad = () => {
    if (!selectedTemplateId) {
      return;
    }
    setRequestedTemplateId(selectedTemplateId);
    setTemplateLoadNonce((prev) => prev + 1);
  };

  const handleLoadTemplateClick = () => {
    if (!selectedTemplateId) {
      return;
    }
    if (versions.length > 0) {
      setIsTemplateConfirmOpen(true);
      return;
    }
    triggerTemplateLoad();
  };

  const editDraft = (updater: (prev: PlanDraft) => PlanDraft) => {
    setDraft(updater);
    setIsDirty(true);
  };

  const updateDraft = (updater: (prev: PlanDraft) => PlanDraft) => {
    editDraft(updater);
    if (Object.keys(fieldErrors).length > 0) {
      setFieldErrors({});
      setSummaryErrors([]);
    }
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (createVersion.isPending || isWithdrawn) {
      return;
    }
    setSavedNotice(null);
    setSubmitError(null);

    const validation = validatePlanDraft(draft);
    setFieldErrors(validation.fieldErrors);
    setSummaryErrors(validation.summaryErrors);
    if (!validation.isValid) {
      return;
    }

    const targetPatientId = patientId;
    const epoch = ++submitEpochRef.current;

    try {
      const response = await createVersion.mutateAsync(
        draftToCreatePlanVersionRequest(draft),
      );
      if (
        !mountedRef.current ||
        activePatientIdRef.current !== targetPatientId ||
        submitEpochRef.current !== epoch
      ) {
        return;
      }
      setSavedNotice(
        formatSavedPlanNotice(
          response.version_number,
          response.cancelled_occurrences,
        ),
      );
      setDraft((prev) => ({ ...prev, changeNote: "" }));
      setFieldErrors({});
      setSummaryErrors([]);
      setIsDirty(false);
    } catch (error) {
      if (
        !mountedRef.current ||
        activePatientIdRef.current !== targetPatientId ||
        submitEpochRef.current !== epoch
      ) {
        return;
      }
      setSubmitError(mapDomainErrorMessage(error, RU.planEditor.saveError));
    }
  };

  const enabledCheckinsCount = draft.checkins.filter((c) => c.enabled).length;

  return (
    <div className="min-w-0 max-w-full space-y-6">
      <PageHeader
        backTo={patientId ? `/patients/${patientId}` : "/patients"}
        backLabel={RU.planEditor.backToPatient}
        title={RU.routes.planEditor.title}
        subtitle={patient?.display_name ?? RU.routes.planEditor.subtitle}
        badges={<Badge variant="watch">{RU.common.illustrativeProtocol}</Badge>}
      />

      <Alert variant="info">{RU.planEditor.illustrativeBanner}</Alert>
      {isWithdrawn ? (
        <Alert variant="warning">{RU.planEditor.withdrawnWarning}</Alert>
      ) : null}

      {versionsQuery.isLoading || detailQuery.isLoading ? (
        <LoadingState />
      ) : versionsQuery.isError || detailQuery.isError ? (
        <ErrorState
          message={mapDomainErrorMessage(
            versionsQuery.error ?? detailQuery.error,
            RU.planEditor.loadError,
          )}
          onRetry={() => {
            void versionsQuery.refetch();
            void detailQuery.refetch();
          }}
        />
      ) : (
        <div className="space-y-6">
          <Tabs
            ariaLabel={RU.planEditor.tabsAriaLabel}
            value={activeTab}
            onChange={setActiveTab}
            items={tabs}
          />

          {activeTab === "history" ? (
            <PlanVersionHistoryTab
              versions={versions}
              currentVersionId={detailQuery.data?.active_plan?.current_version_id}
            />
          ) : (
            <form
              onSubmit={(event) => void handleSubmit(event)}
              className="space-y-6"
              noValidate
            >
              <fieldset disabled={isWithdrawn} className="min-w-0 space-y-6">
              <PlanTemplateSection
                hasExistingVersions={versions.length > 0}
                templateOptions={templateOptions}
                selectedTemplateId={selectedTemplateId}
                isLoadingProtocols={protocolsQuery.isLoading}
                isProtocolsError={protocolsQuery.isError}
                isFetchingTemplate={protocolDetailQuery.isFetching}
                isTemplateError={protocolDetailQuery.isError}
                isConfirmOpen={isTemplateConfirmOpen}
                onSelectTemplateId={setSelectedTemplateId}
                onLoadTemplateClick={handleLoadTemplateClick}
                onCloseConfirm={() => setIsTemplateConfirmOpen(false)}
                onConfirmReplace={() => {
                  setIsTemplateConfirmOpen(false);
                  triggerTemplateLoad();
                }}
              />

              <PlanItemsSection
                items={draft.items}
                fieldErrors={fieldErrors}
                onAddItem={() => updateDraft((prev) => addPlanItemToDraft(prev))}
                onRemoveItem={(index) =>
                  updateDraft((prev) => removePlanItemFromDraft(prev, index))
                }
                onDuplicateItem={(index) =>
                  updateDraft((prev) => duplicatePlanItemInDraft(prev, index))
                }
                onUpdateItem={(index, patch) =>
                  editDraft((prev) => updatePlanItemInDraft(prev, index, patch))
                }
              />

              <PlanCheckinsSection
                checkins={draft.checkins}
                referencedKeys={referencedKeys}
                fieldErrors={fieldErrors}
                onAddCheckin={() => updateDraft((prev) => addCheckinToDraft(prev))}
                onRemoveCheckin={(index) =>
                  updateDraft((prev) => removeCheckinFromDraft(prev, index))
                }
                onUpdateCheckin={(index, patch) =>
                  editDraft((prev) => updateCheckinInDraft(prev, index, patch))
                }
              />

              <PlanMetricsAndFaqSection
                metrics={draft.metrics}
                faq={draft.faq}
                referencedMetricKeys={referencedKeys.metricKeys}
                fieldErrors={fieldErrors}
                onAddMetric={() => updateDraft((prev) => addMetricToDraft(prev))}
                onRemoveMetric={(index) =>
                  updateDraft((prev) => removeMetricFromDraft(prev, index))
                }
                onUpdateMetric={(index, patch) =>
                  editDraft((prev) => updateMetricInDraft(prev, index, patch))
                }
                onAddFaq={() => updateDraft((prev) => addFaqToDraft(prev))}
                onRemoveFaq={(index) =>
                  updateDraft((prev) => removeFaqFromDraft(prev, index))
                }
                onUpdateFaq={(index, patch) =>
                  editDraft((prev) => updateFaqInDraft(prev, index, patch))
                }
              />

              <PlanSafetyAndCardsSection
                redFlagKeywords={draft.redFlagKeywords}
                educationalCards={draft.educationalCards}
                fieldErrors={fieldErrors}
                onAddRedFlagKeyword={() =>
                  updateDraft((prev) => addRedFlagKeywordToDraft(prev))
                }
                onRemoveRedFlagKeyword={(index) =>
                  updateDraft((prev) => removeRedFlagKeywordFromDraft(prev, index))
                }
                onUpdateRedFlagKeyword={(index, value) =>
                  editDraft((prev) =>
                    updateRedFlagKeywordInDraft(prev, index, value),
                  )
                }
                onAddCard={() => updateDraft((prev) => addCardToDraft(prev))}
                onRemoveCard={(index) =>
                  updateDraft((prev) => removeCardFromDraft(prev, index))
                }
                onUpdateCard={(index, patch) =>
                  editDraft((prev) => updateCardInDraft(prev, index, patch))
                }
              />

              <PlanTriageRulesSection
                triageDefaultLevel={draft.triageDefaultLevel}
                enabledCheckinsCount={enabledCheckinsCount}
                educationalCardsCount={draft.educationalCards.length}
                redFlagKeywordsCount={draft.redFlagKeywords.length}
                triageRules={draft.triageRules}
                ruleDescriptions={ruleDescriptions}
              />

              <PlanSaveSection
                changeNote={draft.changeNote}
                changeNoteError={fieldErrors["changeNote"]}
                summaryErrors={summaryErrors}
                submitError={submitError}
                savedNotice={savedNotice}
                isWithdrawn={isWithdrawn}
                isSaving={createVersion.isPending}
                onChangeNote={(value) => {
                  editDraft((prev) => ({ ...prev, changeNote: value }));
                  if (fieldErrors["changeNote"]) {
                    setFieldErrors((prev) => {
                      const next = { ...prev };
                      delete next["changeNote"];
                      return next;
                    });
                  }
                }}
              />
              </fieldset>
            </form>
          )}
        </div>
      )}
    </div>
  );
}
