'use server';
// Roads_Manager planning: work packages (9.6, 9.8), Work_Orders (10.1, 10.2, 10.8) and
// Budget_Allocations (12.1-12.3).
import { BudgetAllocationSchema, WorkOrderSchema, WorkPackageSchema, validated } from '@roadfix/api-client';
import type { ActionState } from '../../../../lib/action-state';
import { financeClient, riskClient, workOrdersClient } from '../../../../lib/api';
import { formatRand } from '../../../../lib/format';
import { FormProblem, runAction } from '../../../../lib/operations-actions';
import { budgetAllocationBody, BudgetFormSchema, PlanningFormSchema } from '../../../../lib/operations-forms';

const ACTIONS = {
  'work-package': 'The work package',
  'work-order': 'The Work_Order',
  'work-order-package': 'The Work_Order',
} as const;

/** One action for the ranked-list form: the submit button's `intent` chooses what is created. */
export async function planWork(_previous: ActionState, formData: FormData): Promise<ActionState> {
  const intent = formData.get('intent');
  return runAction({
    page: 'planning',
    action: typeof intent === 'string' && intent in ACTIONS ? ACTIONS[intent as keyof typeof ACTIONS] : 'The request',
    schema: PlanningFormSchema,
    formData,
    perform: async (input, { session, config }) => {
      const authority = input.authority_id === null ? {} : { authority_id: input.authority_id };
      if (input.intent === 'work-package') {
        const created = await validated(
          riskClient(config, session.accessToken).POST('/work-packages', {
            body: { incident_ids: input.incident_ids, distance_m: input.distance_m, ...authority },
          }),
          WorkPackageSchema,
          'POST /work-packages',
        );
        return `Work package ${created.work_package_id} created with ${String(created.incident_ids.length)} Incidents within ${String(created.distance_m)} m.`;
      }
      const body =
        input.intent === 'work-order'
          ? { incident_ids: input.incident_ids, contractor_id: input.contractor_id, ...authority }
          : { work_package_id: input.work_package_id, contractor_id: input.contractor_id, ...authority };
      const order = await validated(
        workOrdersClient(config, session.accessToken).POST('/work-orders', { body }),
        WorkOrderSchema,
        'POST /work-orders',
      );
      return `Work_Order ${order.work_order_id} created for ${String(order.incident_ids.length)} Incidents; they are now scheduled.`;
    },
  });
}

export async function recordBudget(_previous: ActionState, formData: FormData): Promise<ActionState> {
  return runAction({
    page: 'budgets',
    action: 'The Budget_Allocation',
    schema: BudgetFormSchema,
    formData,
    perform: async (input, { session, config }) => {
      const body = budgetAllocationBody(input);
      if (!body.ok) {
        throw new FormProblem(body.problems);
      }
      const stored = await validated(
        financeClient(config, session.accessToken).PUT('/authorities/{authority_id}/budget-allocations/{financial_year}', {
          params: { path: { authority_id: input.authority_id, financial_year: input.financial_year } },
          body: body.body,
        }),
        BudgetAllocationSchema,
        'PUT /authorities/{authority_id}/budget-allocations/{financial_year}',
      );
      return `Budget_Allocation of ${formatRand(stored.amount) ?? stored.amount} recorded for ${stored.financial_year.label}.`;
    },
  });
}
