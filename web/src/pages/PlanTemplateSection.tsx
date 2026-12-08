import {
  Alert,
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  Dialog,
  Select,
  type SelectOption,
} from "../components/ui";
import { PLAN_EDITOR_RU } from "../i18n/planEditor";
import { RU } from "../i18n/ru";

export interface PlanTemplateSectionProps {
  hasExistingVersions: boolean;
  templateOptions: ReadonlyArray<SelectOption>;
  selectedTemplateId: string;
  isLoadingProtocols: boolean;
  isProtocolsError?: boolean;
  isFetchingTemplate: boolean;
  isTemplateError: boolean;
  isConfirmOpen: boolean;
  onSelectTemplateId: (templateId: string) => void;
  onLoadTemplateClick: () => void;
  onCloseConfirm: () => void;
  onConfirmReplace: () => void;
}

export function PlanTemplateSection({
  hasExistingVersions,
  templateOptions,
  selectedTemplateId,
  isLoadingProtocols,
  isProtocolsError = false,
  isFetchingTemplate,
  isTemplateError,
  isConfirmOpen,
  onSelectTemplateId,
  onLoadTemplateClick,
  onCloseConfirm,
  onConfirmReplace,
}: PlanTemplateSectionProps) {
  return (
    <>
      <Card>
        <CardHeader>
          <CardTitle>{RU.planEditor.templateSeedTitle}</CardTitle>
          <CardDescription>
            {hasExistingVersions
              ? PLAN_EDITOR_RU.template.existingDescription
              : RU.planEditor.templateSeedDescription}
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
            <div className="flex-1">
              <Select
                label={RU.planEditor.templateSelectLabel}
                options={templateOptions}
                value={selectedTemplateId}
                disabled={isLoadingProtocols}
                onChange={(event) => onSelectTemplateId(event.target.value)}
              />
            </div>
            <Button
              type="button"
              variant="secondary"
              disabled={!selectedTemplateId}
              loading={isFetchingTemplate}
              onClick={onLoadTemplateClick}
            >
              {isFetchingTemplate
                ? RU.planEditor.loadingTemplate
                : hasExistingVersions
                  ? PLAN_EDITOR_RU.template.replaceButton
                  : RU.planEditor.loadTemplateButton}
            </Button>
          </div>
          {isProtocolsError ? (
            <Alert variant="warning">{RU.patients.protocolsLoadError}</Alert>
          ) : null}
          {isTemplateError ? (
            <Alert variant="error">{RU.planEditor.templateLoadError}</Alert>
          ) : null}
        </CardContent>
      </Card>

      <Dialog
        open={isConfirmOpen}
        onClose={onCloseConfirm}
        title={PLAN_EDITOR_RU.template.confirmTitle}
        description={PLAN_EDITOR_RU.template.confirmDescription}
        maxWidth="sm"
      >
        <div className="flex flex-wrap justify-end gap-2">
          <Button type="button" variant="secondary" onClick={onCloseConfirm}>
            {RU.common.cancel}
          </Button>
          <Button type="button" variant="primary" onClick={onConfirmReplace}>
            {PLAN_EDITOR_RU.template.confirmAction}
          </Button>
        </div>
      </Dialog>
    </>
  );
}
