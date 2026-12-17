'use client';
// Filters for Authority, Severity, reported date range and road class (Requirement 3.12). The
// form edits a draft; the parent reloads the Campaign_Metrics with all applied filters combined.
import { SEVERITIES, type Severity } from '@roadfix/api-client';
import { useId, useState, type SubmitEvent } from 'react';

import {
  EMPTY_FILTERS,
  ROAD_CLASSES,
  filterErrors,
  hasFilters,
  isoDate,
  parseAuthorityList,
  type DashboardFilters,
} from '../../../../lib/campaign-dashboard';

export interface FiltersFormProps {
  /** Filters of the displayed metrics. Remount the form (`key`) when they change. */
  filters: DashboardFilters;
  /** Participating Authorities of the Campaign, offered as choices. */
  participants: readonly { authority_id: string; authority_name: string }[];
  disabled: boolean;
  onApply: (filters: DashboardFilters) => void;
}

function toggle<T>(items: readonly T[], item: T, on: boolean, order: readonly T[]): T[] {
  const next = new Set(items);
  if (on) {
    next.add(item);
  } else {
    next.delete(item);
  }
  return order.filter((candidate) => next.has(candidate));
}

export function FiltersForm({ filters, participants, disabled, onApply }: FiltersFormProps) {
  const id = useId();
  const participantIds = participants.map((p) => p.authority_id);
  const [authorities, setAuthorities] = useState(filters.authorities.filter((a) => participantIds.includes(a)));
  const [otherAuthorities, setOtherAuthorities] = useState(filters.authorities.filter((a) => !participantIds.includes(a)).join(', '));
  const [severities, setSeverities] = useState<Severity[]>(filters.severities);
  const [reportedFrom, setReportedFrom] = useState(filters.reportedFrom ?? '');
  const [reportedTo, setReportedTo] = useState(filters.reportedTo ?? '');
  const [roadClasses, setRoadClasses] = useState<number[]>(filters.roadClasses);
  const [errors, setErrors] = useState<string[]>([]);

  function draft(): DashboardFilters {
    return {
      authorities: [...new Set([...authorities, ...parseAuthorityList(otherAuthorities)])],
      severities,
      reportedFrom: isoDate(reportedFrom),
      reportedTo: isoDate(reportedTo),
      roadClasses,
    };
  }

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const next = draft();
    const problems = filterErrors(next);
    setErrors(problems);
    if (problems.length === 0) {
      onApply(next);
    }
  }

  return (
    <form className="filters" onSubmit={submit} aria-labelledby={`${id}-title`}>
      <h2 id={`${id}-title`}>Filters</h2>
      <div className="filters__fields">
        <fieldset>
          <legend>Authority</legend>
          {participants.length === 0 ? <p className="note">No Authority has confirmed participation yet.</p> : null}
          {participants.map((participant) => (
            <label key={participant.authority_id} className="check">
              <input
                type="checkbox"
                checked={authorities.includes(participant.authority_id)}
                onChange={(event) => {
                  setAuthorities(toggle(authorities, participant.authority_id, event.target.checked, participantIds));
                }}
              />
              {participant.authority_name}
            </label>
          ))}
          <label htmlFor={`${id}-other`}>Other Authority identifiers (comma-separated)</label>
          <input
            id={`${id}-other`}
            type="text"
            value={otherAuthorities}
            onChange={(event) => {
              setOtherAuthorities(event.target.value);
            }}
          />
        </fieldset>
        <fieldset>
          <legend>Severity</legend>
          {SEVERITIES.map((severity) => (
            <label key={severity} className="check">
              <input
                type="checkbox"
                checked={severities.includes(severity)}
                onChange={(event) => {
                  setSeverities(toggle(severities, severity, event.target.checked, SEVERITIES));
                }}
              />
              {severity}
            </label>
          ))}
        </fieldset>
        <fieldset>
          <legend>Reported date (SAST)</legend>
          <label htmlFor={`${id}-from`}>From</label>
          <input
            id={`${id}-from`}
            type="date"
            value={reportedFrom}
            onChange={(event) => {
              setReportedFrom(event.target.value);
            }}
          />
          <label htmlFor={`${id}-to`}>To</label>
          <input
            id={`${id}-to`}
            type="date"
            value={reportedTo}
            min={reportedFrom || undefined}
            onChange={(event) => {
              setReportedTo(event.target.value);
            }}
          />
        </fieldset>
        <fieldset>
          <legend>Road class</legend>
          {ROAD_CLASSES.map((roadClass) => (
            <label key={roadClass} className="check">
              <input
                type="checkbox"
                checked={roadClasses.includes(roadClass)}
                onChange={(event) => {
                  setRoadClasses(toggle(roadClasses, roadClass, event.target.checked, ROAD_CLASSES));
                }}
              />
              Class {roadClass}
            </label>
          ))}
        </fieldset>
      </div>
      {errors.length > 0 ? (
        <ul className="form-errors" role="alert">
          {errors.map((error) => (
            <li key={error}>{error}</li>
          ))}
        </ul>
      ) : null}
      <div className="filters__actions">
        <button type="submit" disabled={disabled}>
          Apply filters
        </button>
        <button
          type="button"
          disabled={disabled || !hasFilters(filters)}
          onClick={() => {
            onApply(EMPTY_FILTERS);
          }}
        >
          Clear filters
        </button>
      </div>
    </form>
  );
}
