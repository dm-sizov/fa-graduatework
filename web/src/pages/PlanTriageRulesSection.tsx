import type { components } from "../api/schema";
import {
  Badge,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "../components/ui";
import type { TriageLevel } from "../hooks/usePatients";
import { PLAN_EDITOR_RU } from "../i18n/planEditor";
import { RU } from "../i18n/ru";
import { getTriageBadge } from "../lib/clinical";

type TriageRuleSpecInput = components["schemas"]["TriageRuleSpec-Input"];

export interface PlanTriageRulesSectionProps {
  triageDefaultLevel: TriageLevel;
  enabledCheckinsCount: number;
  educationalCardsCount: number;
  redFlagKeywordsCount: number;
  triageRules: ReadonlyArray<TriageRuleSpecInput>;
  ruleDescriptions: ReadonlyArray<string>;
}

function pluralizeRu(
  count: number,
  forms: readonly [string, string, string],
): string {
  const abs = Math.abs(count) % 100;
  const last = abs % 10;
  if (abs > 10 && abs < 20) return forms[2];
  if (last === 1) return forms[0];
  if (last >= 2 && last <= 4) return forms[1];
  return forms[2];
}

export function PlanTriageRulesSection({
  triageDefaultLevel,
  enabledCheckinsCount,
  educationalCardsCount,
  redFlagKeywordsCount,
  triageRules,
  ruleDescriptions,
}: PlanTriageRulesSectionProps) {
  const defaultTriageBadge = getTriageBadge(triageDefaultLevel);

  return (
    <Card>
      <CardHeader>
        <CardTitle>{RU.planEditor.triageReadonlyTitle}</CardTitle>
        <CardDescription>
          {PLAN_EDITOR_RU.triageRules.description}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="flex flex-wrap items-center gap-3 text-xs text-ink-secondary">
          <span>{RU.planEditor.triageDefaultLabel}</span>
          <Badge variant={defaultTriageBadge.variant}>
            {defaultTriageBadge.label}
          </Badge>
          <span className="tabular-nums">
            {RU.planEditor.triagePreservedCounts} {enabledCheckinsCount}{" "}
            {pluralizeRu(
              enabledCheckinsCount,
              RU.planEditor.triageCheckinsForms,
            )}
            , {educationalCardsCount}{" "}
            {pluralizeRu(educationalCardsCount, RU.planEditor.triageCardsForms)}
            , {redFlagKeywordsCount}{" "}
            {pluralizeRu(
              redFlagKeywordsCount,
              RU.planEditor.triageRedFlagsForms,
            )}
          </span>
        </div>

        {triageRules.length === 0 ? (
          <p className="text-sm text-ink-muted">
            {RU.planEditor.triageRulesEmpty}
          </p>
        ) : (
          <ul className="space-y-2">
            {triageRules.map((rule, ruleIndex) => {
              const ruleBadge = getTriageBadge(rule.level);
              const summary =
                ruleDescriptions[ruleIndex] ??
                PLAN_EDITOR_RU.triageRules.ruleSummaryFallback;
              return (
                <li
                  key={rule.code}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border bg-canvas px-3 py-2 text-sm"
                >
                  <span className="min-w-0 flex-1 text-sm text-ink">
                    {summary}
                  </span>
                  <div className="flex shrink-0 flex-wrap items-center gap-2">
                    <Badge variant={ruleBadge.variant}>
                      {ruleBadge.label}
                    </Badge>
                    {rule.is_red_flag ? (
                      <Badge variant="urgent">
                        {RU.planEditor.redFlagBadge}
                      </Badge>
                    ) : null}
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}
