'use client';
// A form that submits to an operations Server Action and shows its result: a confirmation, or the
// refusal with each failing value. The entered values stay in the form after a refusal so they
// can be corrected (the form is not reset the way a plain `action` form is).
import { Alert } from '@roadfix/ui';
import { startTransition, useActionState, useEffect, useRef, type ReactNode, type SubmitEvent } from 'react';
import { IDLE, type OperationsAction } from '../lib/action-state';

export interface ActionFormProps {
  action: OperationsAction;
  /** Label of the form's own submit button; leave out when `children` hold the submit buttons. */
  submitLabel?: string;
  /** Clear the form after a confirmed change (for create forms). */
  resetOnSuccess?: boolean;
  /** Accessible name of the form. */
  label?: string;
  className?: string;
  children: ReactNode;
}

export function ActionForm({ action, submitLabel, resetOnSuccess = false, label, className, children }: ActionFormProps) {
  const [state, dispatch, pending] = useActionState(action, IDLE);
  const form = useRef<HTMLFormElement>(null);

  useEffect(() => {
    if (state.status === 'done' && resetOnSuccess) {
      form.current?.reset();
    }
  }, [state, resetOnSuccess]);

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const submitter = event.nativeEvent.submitter;
    const data = new FormData(event.currentTarget, submitter instanceof HTMLButtonElement ? submitter : null);
    startTransition(() => {
      dispatch(data);
    });
  }

  return (
    <form ref={form} className={className ?? 'action-form'} onSubmit={submit} aria-label={label} aria-busy={pending} noValidate>
      <fieldset className="action-form__fields" disabled={pending}>
        {children}
        {submitLabel === undefined ? null : (
          <div className="action-form__actions">
            <button type="submit">{pending ? 'Saving…' : submitLabel}</button>
          </div>
        )}
      </fieldset>
      {state.status === 'done' ? <Alert key={state.at} title={state.message} /> : null}
      {state.status === 'failed' ? (
        <Alert key={state.at} tone="error" title={state.failure.message}>
          {state.failure.fieldErrors.length > 0 ? (
            <ul className="form-errors">
              {state.failure.fieldErrors.map((error, index) => (
                <li key={`${String(index)}-${error}`}>{error}</li>
              ))}
            </ul>
          ) : undefined}
        </Alert>
      ) : null}
    </form>
  );
}
