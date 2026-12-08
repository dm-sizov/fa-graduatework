import { InviteUrlBox } from "../components/clinical/InviteUrlBox";
import { Alert, Button, Dialog } from "../components/ui";
import type { InviteResponse } from "../hooks/usePatients";
import { RU } from "../i18n/ru";

export interface PatientDetailDialogsProps {
  completeDialogOpen: boolean;
  completeError: string | null;
  isCompletingPlan: boolean;
  onCloseCompleteDialog: () => void;
  onConfirmCompletePlan: () => void;
  inviteDialogOpen: boolean;
  issuedInvite: InviteResponse | null;
  onCloseInviteDialog: () => void;
}

export function PatientDetailDialogs({
  completeDialogOpen,
  completeError,
  isCompletingPlan,
  onCloseCompleteDialog,
  onConfirmCompletePlan,
  inviteDialogOpen,
  issuedInvite,
  onCloseInviteDialog,
}: PatientDetailDialogsProps) {
  return (
    <>
      <Dialog
        open={completeDialogOpen}
        onClose={() => {
          if (!isCompletingPlan) {
            onCloseCompleteDialog();
          }
        }}
        title={RU.patientDetail.completePlanTitle}
        description={RU.patientDetail.completePlanDescription}
        maxWidth="md"
      >
        <div className="space-y-4">
          {completeError ? <Alert variant="error">{completeError}</Alert> : null}
          <div className="flex flex-wrap items-center justify-end gap-2">
            <Button
              type="button"
              variant="secondary"
              disabled={isCompletingPlan}
              onClick={onCloseCompleteDialog}
            >
              {RU.common.cancel}
            </Button>
            <Button
              type="button"
              variant="primary"
              loading={isCompletingPlan}
              onClick={onConfirmCompletePlan}
            >
              {isCompletingPlan
                ? RU.patientDetail.completingPlan
                : RU.patientDetail.completePlanConfirm}
            </Button>
          </div>
        </div>
      </Dialog>

      <Dialog
        open={inviteDialogOpen}
        onClose={onCloseInviteDialog}
        title={RU.patientDetail.reissueInviteTitle}
        description={RU.patientDetail.reissueInviteDescription}
        maxWidth="md"
      >
        {issuedInvite ? (
          <div className="space-y-4">
            <InviteUrlBox
              inviteUrl={issuedInvite.invite_url}
              expiresAt={issuedInvite.expires_at}
              label={RU.patientDetail.inviteUrlLabel}
              hint={RU.patientDetail.inviteHint}
            />
            <div className="flex justify-end">
              <Button
                type="button"
                variant="primary"
                onClick={onCloseInviteDialog}
              >
                {RU.common.done}
              </Button>
            </div>
          </div>
        ) : null}
      </Dialog>
    </>
  );
}
