from __future__ import annotations

from typing import NewType
from uuid import UUID

DoctorId = NewType("DoctorId", UUID)
DoctorSessionId = NewType("DoctorSessionId", UUID)
PatientId = NewType("PatientId", UUID)
PatientPseudoId = NewType("PatientPseudoId", UUID)
InviteId = NewType("InviteId", UUID)
ConsentId = NewType("ConsentId", UUID)

ProtocolTemplateId = NewType("ProtocolTemplateId", UUID)
PlanId = NewType("PlanId", UUID)
PlanVersionId = NewType("PlanVersionId", UUID)
PlanItemId = NewType("PlanItemId", UUID)
CheckinDefId = NewType("CheckinDefId", UUID)
MetricDefId = NewType("MetricDefId", UUID)
TriageRuleId = NewType("TriageRuleId", UUID)

OccurrenceId = NewType("OccurrenceId", UUID)
AdherenceEventId = NewType("AdherenceEventId", UUID)
CheckinResponseId = NewType("CheckinResponseId", UUID)
MetricEntryId = NewType("MetricEntryId", UUID)
TriageSessionId = NewType("TriageSessionId", UUID)
EscalationId = NewType("EscalationId", UUID)

ConsultationId = NewType("ConsultationId", UUID)
ConsultationMessageId = NewType("ConsultationMessageId", UUID)
ConsultationAttachmentId = NewType("ConsultationAttachmentId", UUID)
LlmArtifactId = NewType("LlmArtifactId", UUID)
OutboxId = NewType("OutboxId", UUID)
EventLogId = NewType("EventLogId", UUID)
DoctorAuditId = NewType("DoctorAuditId", UUID)

__all__ = [
    "AdherenceEventId",
    "CheckinDefId",
    "CheckinResponseId",
    "ConsentId",
    "ConsultationAttachmentId",
    "ConsultationId",
    "ConsultationMessageId",
    "DoctorAuditId",
    "DoctorId",
    "DoctorSessionId",
    "EscalationId",
    "EventLogId",
    "InviteId",
    "LlmArtifactId",
    "MetricDefId",
    "MetricEntryId",
    "OccurrenceId",
    "OutboxId",
    "PatientId",
    "PatientPseudoId",
    "PlanId",
    "PlanItemId",
    "PlanVersionId",
    "ProtocolTemplateId",
    "TriageRuleId",
    "TriageSessionId",
]
