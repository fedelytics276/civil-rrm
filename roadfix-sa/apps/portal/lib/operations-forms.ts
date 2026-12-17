// Form input of the operations pages, validated with Zod before anything is sent to a service.
// The schemas check shape and basic ranges so the user gets every problem at once; the services
// still apply the full business rules and answer with their own field errors. Pure functions only.
import {
  CampaignTargetMeasureSchema,
  INCIDENT_REJECTION_REASONS,
  RiskFactorSchema,
  RoleSchema,
  SeveritySchema,
  type RiskFactor,
} from '@roadfix/api-client';
import { z } from 'zod';

/** Form fields; a name ending in `[]` collects every value of that name into an array. */
export type FormValues = Record<string, string | string[]>;

/** The string values of a submitted form. Files are ignored (uploads use their own route). */
export function formValues(formData: FormData): FormValues {
  const values: FormValues = {};
  for (const [name, value] of formData.entries()) {
    if (typeof value !== 'string') {
      continue;
    }
    if (name.endsWith('[]')) {
      const key = name.slice(0, -2);
      const list = values[key];
      values[key] = Array.isArray(list) ? [...list, value] : [value];
    } else {
      values[name] = value;
    }
  }
  return values;
}

/** `field: message` for each Zod issue, in form order. */
export function issueMessages(error: z.ZodError): string[] {
  return error.issues.map((issue) => {
    const path = issue.path.map(String).join('.');
    return path === '' ? issue.message : `${path}: ${issue.message}`;
  });
}

const blank = (value: unknown): boolean => value === undefined || (typeof value === 'string' && value.trim() === '');
const trimmed = (value: unknown): unknown => (typeof value === 'string' ? value.trim() : value);

/** A required text value, trimmed. */
function requiredText(label: string, max = 100) {
  return z.preprocess(
    trimmed,
    z.string({ error: `${label} is required` }).min(1, `${label} is required`).max(max, `${label} has at most ${String(max)} characters`),
  );
}

/** An optional text value: blank becomes `null`. */
function optionalText(label: string, max = 100) {
  return z.preprocess(
    (value) => (blank(value) ? null : trimmed(value)),
    z.string().max(max, `${label} has at most ${String(max)} characters`).nullable(),
  );
}

function id(label: string) {
  return z.preprocess(trimmed, z.uuid({ error: `${label} is not a valid identifier` }));
}

function optionalId(label: string) {
  return z.preprocess((value) => (blank(value) ? null : trimmed(value)), z.uuid({ error: `${label} is not a valid identifier` }).nullable());
}

/** A whole number in `[min, max]`; blank is "required". */
function wholeNumber(label: string, min: number, max: number) {
  return z.preprocess(
    (value) => (blank(value) ? undefined : Number(trimmed(value))),
    z
      .number({ error: `${label} is required` })
      .int(`${label} must be a whole number`)
      .min(min, `${label} must be from ${String(min)} to ${String(max)}`)
      .max(max, `${label} must be from ${String(min)} to ${String(max)}`),
  );
}

/** An optional number in `[min, max]`: blank becomes `null` (the Platform default applies). */
function optionalNumber(label: string, min: number, max: number, integer = true) {
  const number = z
    .number({ error: `${label} must be a number` })
    .min(min, `${label} must be from ${String(min)} to ${String(max)}`)
    .max(max, `${label} must be from ${String(min)} to ${String(max)}`);
  return z.preprocess(
    (value) => (blank(value) ? null : Number(trimmed(value))),
    (integer ? number.int(`${label} must be a whole number`) : number).nullable(),
  );
}

/** A Rand amount with at most 2 decimal places, sent as a decimal string. */
function randAmount(label: string) {
  return z.preprocess(
    (value) => (typeof value === 'string' ? value.trim().replace(/[\s,]/g, '') : value),
    z
      .string({ error: `${label} is required` })
      .min(1, `${label} is required`)
      .regex(/^\d+(\.\d{1,2})?$/, `${label} must be a Rand amount with at most 2 decimal places`),
  );
}

const isoDate = (label: string) => z.preprocess(trimmed, z.iso.date({ error: `${label} must be a date` }));

/** Values of a `name[]` field as a list (a single value, or none, also arrives as a list). */
function list<T extends z.ZodType>(item: T, size?: { min: number; max: number; message: string }) {
  const array = z.array(item);
  return z.preprocess(
    (value: unknown): unknown[] => (value === undefined ? [] : Array.isArray(value) ? (value as unknown[]) : [value]),
    size === undefined ? array : array.min(size.min, size.message).max(size.max, size.message),
  );
}

// --- Triage_Officer (5.5-5.7) ---------------------------------------------------------------------

export const VerifyFormSchema = z.object({
  incident_id: id('Incident'),
  severity: z.enum(SeveritySchema.options, { error: 'Choose a Severity: Low, Medium, High or Critical' }),
});

export const RejectFormSchema = z.object({
  incident_id: id('Incident'),
  reason: z.enum(INCIDENT_REJECTION_REASONS, {
    error: 'Choose a rejection reason: "not a pothole", "duplicate" or "private property"',
  }),
});

export const MergeFormSchema = z
  .object({
    surviving_incident_id: id('Surviving Incident'),
    duplicate_incident_id: id('Duplicate Incident'),
  })
  .refine((value) => value.surviving_incident_id !== value.duplicate_incident_id, {
    path: ['duplicate_incident_id'],
    error: 'Choose two different Incidents',
  });

// --- War_Room (1.7, 6.5, 6.8, 6.9) ------------------------------------------------------------------

export const AssignAuthorityFormSchema = z.object({
  incident_id: id('Incident'),
  authority_id: requiredText('Authority'),
});

export const AssignGeographyFormSchema = z.object({
  incident_id: id('Incident'),
  municipality_id: requiredText('Municipality'),
  settlement_area_id: requiredText('Settlement_Area'),
});

export const ResolveDisputeFormSchema = z
  .object({
    dispute_id: id('Dispute'),
    resolution: z.enum(['reassigned', 'confirmed'], { error: 'Choose how to resolve the dispute' }),
    authority_id: optionalText('Authority'),
  })
  .refine((value) => value.resolution === 'confirmed' || value.authority_id !== null, {
    path: ['authority_id'],
    error: 'Choose the Authority to reassign the Incident to',
  });

// --- Campaigns (2.1, 2.6) ---------------------------------------------------------------------------

const TargetRowSchema = z.object({
  geographic_unit_id: requiredText('Geographic_Unit'),
  measure: CampaignTargetMeasureSchema,
  severity: SeveritySchema.nullable(),
  value: z.preprocess((value) => (blank(value) ? undefined : Number(trimmed(value))), z.number({ error: 'Target value is required' })),
});

export const CampaignFormSchema = z.object({
  name: requiredText('Name'),
  start_date: isoDate('Start date'),
  end_date: isoDate('End date'),
  scope: z.preprocess(
    (value) =>
      typeof value === 'string'
        ? value
            .split(/[\s,]+/)
            .map((part) => part.trim())
            .filter((part) => part !== '')
        : value,
    z.array(z.string().max(100)).min(1, 'Name at least one Geographic_Unit in the scope'),
  ),
  target_unit: list(z.string()),
  target_measure: list(z.string()),
  target_severity: list(z.string()),
  target_value: list(z.string()),
});
export type CampaignForm = z.infer<typeof CampaignFormSchema>;

/**
 * The `POST /campaigns` body of a validated form: target rows with no Geographic_Unit and no
 * value are left out; a half-filled row is a problem named by its row number.
 */
export function campaignDefinition(form: CampaignForm): { ok: true; body: Record<string, unknown> } | { ok: false; problems: string[] } {
  const problems: string[] = [];
  const targets: z.infer<typeof TargetRowSchema>[] = [];
  form.target_unit.forEach((unit, index) => {
    const value = form.target_value[index] ?? '';
    if (unit.trim() === '' && value.trim() === '') {
      return;
    }
    const severity = form.target_severity[index] ?? '';
    const row = TargetRowSchema.safeParse({
      geographic_unit_id: unit,
      measure: form.target_measure[index],
      severity: severity === '' ? null : severity,
      value,
    });
    if (row.success) {
      targets.push(row.data);
    } else {
      problems.push(...issueMessages(row.error).map((message) => `targets[${String(index)}].${message}`));
    }
  });
  if (targets.length === 0 && problems.length === 0) {
    problems.push('targets: Set at least one target');
  }
  if (problems.length > 0) {
    return { ok: false, problems };
  }
  return {
    ok: true,
    body: {
      name: form.name,
      start_date: form.start_date,
      end_date: form.end_date,
      scope: form.scope,
      targets: targets.map(({ severity, ...target }) => (severity === null ? target : { ...target, severity })),
    },
  };
}

export const ParticipationFormSchema = z.object({
  campaign_id: id('Campaign'),
  authority_id: requiredText('Authority'),
});

// --- Roads_Manager planning and Work_Orders (9.6, 10.1) ------------------------------------------

export const PLANNING_INTENTS = ['work-package', 'work-order', 'work-order-package'] as const;
export type PlanningIntent = (typeof PLANNING_INTENTS)[number];

export const PlanningFormSchema = z.discriminatedUnion('intent', [
  z.object({
    intent: z.literal('work-package'),
    authority_id: optionalText('Authority'),
    incident_ids: list(id('Incident'), { min: 2, max: 200, message: 'Select from 2 to 200 Incidents' }),
    distance_m: wholeNumber('Distance', 50, 5000),
  }),
  z.object({
    intent: z.literal('work-order'),
    authority_id: optionalText('Authority'),
    incident_ids: list(id('Incident'), { min: 1, max: 100, message: 'Select from 1 to 100 Incidents' }),
    contractor_id: id('Contractor or in-house team'),
  }),
  z.object({
    intent: z.literal('work-order-package'),
    authority_id: optionalText('Authority'),
    work_package_id: id('Work package'),
    contractor_id: id('Contractor or in-house team'),
  }),
]);
export type PlanningForm = z.infer<typeof PlanningFormSchema>;

// --- Budgets (12.1, 12.2) ---------------------------------------------------------------------------

export const BudgetFormSchema = z.object({
  authority_id: requiredText('Authority'),
  financial_year: wholeNumber('Financial year', 2000, 2100),
  amount: randAmount('Budget_Allocation'),
  split_unit: list(z.string()),
  split_amount: list(z.string()),
});
export type BudgetForm = z.infer<typeof BudgetFormSchema>;

/** The `PUT` budget body: split rows with neither unit nor amount are left out. */
export function budgetAllocationBody(form: BudgetForm): { ok: true; body: Record<string, unknown> } | { ok: false; problems: string[] } {
  const problems: string[] = [];
  const splits: { geographic_unit_id: string; amount: string }[] = [];
  form.split_unit.forEach((unit, index) => {
    const amount = form.split_amount[index] ?? '';
    if (unit.trim() === '' && amount.trim() === '') {
      return;
    }
    const row = z
      .object({ geographic_unit_id: requiredText('Geographic_Unit'), amount: randAmount('Amount') })
      .safeParse({ geographic_unit_id: unit, amount });
    if (row.success) {
      splits.push(row.data);
    } else {
      problems.push(...issueMessages(row.error).map((message) => `splits[${String(index)}].${message}`));
    }
  });
  return problems.length > 0 ? { ok: false, problems } : { ok: true, body: { amount: form.amount, splits } };
}

// --- Platform_Administrator configuration (18.1, 18.3) and users (17.9) -----------------------------

/** The values of Requirement 18.1, with the allowed ranges of 18.3. */
export const CONFIG_FIELDS = [
  { name: 'acknowledgement_sla_hours', label: 'Acknowledgement SLA (hours)', min: 1, max: 720 },
  { name: 'repair_sla_low_hours', label: 'Repair SLA, Low (hours)', min: 1, max: 8760 },
  { name: 'repair_sla_medium_hours', label: 'Repair SLA, Medium (hours)', min: 1, max: 8760 },
  { name: 'repair_sla_high_hours', label: 'Repair SLA, High (hours)', min: 1, max: 8760 },
  { name: 'repair_sla_critical_hours', label: 'Repair SLA, Critical (hours)', min: 1, max: 8760 },
  { name: 'merge_distance_m', label: 'Merge distance (m)', min: 1, max: 100 },
  { name: 'inspection_sample_rate_pct', label: 'Inspection sample rate (%)', min: 0, max: 100 },
  { name: 'warranty_period_months', label: 'Warranty_Period (months)', min: 1, max: 60 },
] as const;
export type ConfigFieldName = (typeof CONFIG_FIELDS)[number]['name'];

export const RISK_FACTORS: readonly RiskFactor[] = RiskFactorSchema.options;

export const RISK_FACTOR_LABELS: Record<RiskFactor, string> = {
  severity: 'Severity',
  traffic_volume: 'Traffic volume',
  road_class: 'Road class',
  speed_limit: 'Speed limit',
  proximity_schools: 'Proximity to schools',
  proximity_clinics: 'Proximity to clinics',
  proximity_freight_routes: 'Proximity to freight routes',
  damage_reports: 'Damage or accident Reports',
};

const configValueEntries: [string, z.ZodType<number | null>][] = [
  ...CONFIG_FIELDS.map((field): [string, z.ZodType<number | null>] => [
    field.name,
    optionalNumber(field.label, field.min, field.max, field.name !== 'inspection_sample_rate_pct'),
  ]),
  ...RISK_FACTORS.map((factor): [string, z.ZodType<number | null>] => [
    `risk_weight_${factor}`,
    optionalNumber(`${RISK_FACTOR_LABELS[factor]} weight`, 0, 100),
  ]),
];
const configValueShape: Record<string, z.ZodType<number | null>> = Object.fromEntries(configValueEntries);

export const ConfigFormSchema = z.object({ authority_id: requiredText('Authority'), ...configValueShape });
export type ConfigForm = Record<string, unknown>;

function numberOrNull(value: unknown): number | null {
  return typeof value === 'number' ? value : null;
}

/**
 * The `PUT /authorities/{id}/config` change of a validated form: every 18.1 value, `null` where
 * the field was left blank so the Platform default applies. Risk_Score weights are sent only when
 * at least one is filled in; blank weights then count as 0 (18.3 needs one weight above 0).
 */
export function configChange(form: ConfigForm): Record<string, unknown> {
  const change: Record<string, unknown> = {};
  for (const field of CONFIG_FIELDS) {
    change[field.name] = numberOrNull(form[field.name]);
  }
  const weights = RISK_FACTORS.map((factor) => [factor, numberOrNull(form[`risk_weight_${factor}`])] as const);
  change.risk_weights = weights.every(([, weight]) => weight === null)
    ? null
    : Object.fromEntries(weights.map(([factor, weight]) => [factor, weight ?? 0]));
  return change;
}

export const RoleBindingFormSchema = z.object({
  role: RoleSchema,
  authority_id: optionalText('Authority'),
  contractor_id: optionalId('Contractor'),
});

export const AssignRoleFormSchema = RoleBindingFormSchema.extend({ user_id: id('User') });
export const ChangeRoleFormSchema = RoleBindingFormSchema.extend({ binding_id: id('Role binding') });
export const RevokeRoleFormSchema = z.object({ binding_id: id('Role binding') });

// --- GeoJSON (7.4, 7.6) ------------------------------------------------------------------------------------

/** Requirement 7.4: GeoJSON files over 200 MB are refused before parsing. */
export const MAX_GEOJSON_BYTES = 200 * 1024 * 1024;

export const GeoExportQuerySchema = z
  .object({
    kind: z.enum(['road_segments', 'boundaries'], { error: 'Choose Road_Segments or boundaries' }),
    geographic_unit_id: optionalText('Geographic_Unit'),
    authority_id: optionalText('Authority'),
  })
  .refine((value) => value.geographic_unit_id === null || value.authority_id === null, {
    path: ['authority_id'],
    error: 'Choose the nation, one Geographic_Unit or one Authority, not both',
  });
