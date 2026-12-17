// Small server-rendered building blocks shared by the operations pages.
import Link from 'next/link';
import type { ReactNode } from 'react';
import type { AuthorityOption, IncidentStatus, Severity } from '@roadfix/api-client';
import { Alert } from '@roadfix/ui';
import type { Failure } from '../lib/failures';

/** A failed read, with the service's field problems and a link that loads the page again. */
export function LoadFailure({ failure, retryHref }: { failure: Failure; retryHref: string }) {
  return (
    <Alert tone="error" title={failure.message} action={<Link href={retryHref}>Retry</Link>}>
      {failure.fieldErrors.length > 0 ? (
        <ul className="form-errors">
          {failure.fieldErrors.map((error, index) => (
            <li key={`${String(index)}-${error}`}>{error}</li>
          ))}
        </ul>
      ) : undefined}
    </Alert>
  );
}

/** Page heading with the operations breadcrumb. */
export function OperationsHeader({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <header className="operations-header">
      <nav aria-label="Breadcrumb" className="breadcrumb">
        <ol>
          <li>
            <Link href="/operations">Operations</Link>
          </li>
          <li aria-current="page">{title}</li>
        </ol>
      </nav>
      <h1>{title}</h1>
      {children}
    </header>
  );
}

export function SeverityText({ severity }: { severity: Severity | null }) {
  return <>{severity ?? 'not graded'}</>;
}

export function StatusText({ status }: { status: IncidentStatus }) {
  return <span className="badge">{status}</span>;
}

/** GPS location to 6 decimal places (about 0.1 m). */
export function Location({ longitude, latitude }: { longitude: number; latitude: number }) {
  return (
    <>
      {latitude.toFixed(6)}, {longitude.toFixed(6)}
    </>
  );
}

/** A labelled `<select>` of Authorities. */
export function AuthoritySelect({
  name,
  label,
  authorities,
  defaultValue,
  required = true,
}: {
  name: string;
  label: string;
  authorities: readonly AuthorityOption[];
  defaultValue?: string;
  required?: boolean;
}) {
  return (
    <label className="field">
      <span>{label}</span>
      <select name={name} defaultValue={defaultValue ?? ''} required={required}>
        <option value="">Choose an Authority</option>
        {authorities.map((authority) => (
          <option key={authority.authority_id} value={authority.authority_id}>
            {authority.name} ({authority.authority_id})
          </option>
        ))}
      </select>
    </label>
  );
}

/** A labelled text input. */
export function TextField({
  name,
  label,
  defaultValue,
  hint,
  type = 'text',
  required = false,
  ...rest
}: {
  name: string;
  label: string;
  defaultValue?: string | number;
  hint?: string;
  type?: 'text' | 'number' | 'date' | 'file';
  required?: boolean;
  min?: number;
  max?: number;
  step?: number | 'any';
  maxLength?: number;
  list?: string;
  accept?: string;
}) {
  return (
    <label className="field">
      <span>{label}</span>
      <input name={name} type={type} defaultValue={defaultValue} required={required} {...rest} />
      {hint === undefined ? null : <small className="note">{hint}</small>}
    </label>
  );
}

/** Authority choices for the Authority-scoped roles of a user, as links that switch the page. */
export function AuthoritySwitch({ authorities, selected, href }: { authorities: readonly string[]; selected: string; href: (authority: string) => string }) {
  if (authorities.length < 2) {
    return null;
  }
  return (
    <nav aria-label="Authority" className="authority-switch">
      <span>Authority:</span>
      <ul>
        {authorities.map((authority) => (
          <li key={authority}>
            <Link href={href(authority)} {...(authority === selected ? { 'aria-current': 'page' as const } : {})}>
              {authority}
            </Link>
          </li>
        ))}
      </ul>
    </nav>
  );
}
