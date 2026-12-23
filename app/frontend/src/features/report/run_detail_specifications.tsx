import {
  type RunWithSummary,
  type SafetyDecision,
  isTerminalStatus,
  runGoal,
  uploadRunDocument,
} from '@/shared/api/runs';

import {type ChangeEvent, useState} from 'react';
import {
  FOCUS_OPTIONS,
  TIER_OPTIONS,
  attributeDisplayString,
  criterionDisplayString,
  runOptionLabel,
} from '@/shared/lib/run_spec';
import {
  REPORT_H3_CLASSES,
  ReportDocument,
  ReportList,
} from './run_detail_shell';
import {DOCUMENT_ACCEPT} from '@/shared/lib/document_types';
import {errorMessage} from '@/shared/lib/errors';
import {capitalizeTerm} from '@/shared/lib/text';

function goalDetailsLists(setup: RunWithSummary['config']['setup']): {
  requirements: string[];
  attributes: string[];
  criteria: string[];
} {
  if (!setup) return {requirements: [], attributes: [], criteria: []};
  return {
    requirements: setup.requirements,
    attributes: setup.attributes.map(attributeDisplayString),
    criteria: setup.criteria.map(criterionDisplayString),
  };
}

function specRunLabels(run: RunWithSummary | null): {
  title: string | null;
  tier: string;
  focus: string;
} {
  return {
    title: run?.title || null,
    tier: runOptionLabel(TIER_OPTIONS, run?.config.tier, 'Standard'),
    focus: runOptionLabel(FOCUS_OPTIONS, run?.config.focus, 'Balance'),
  };
}

function specDisplayValues(run: RunWithSummary | null) {
  const {requirements, attributes, criteria} = goalDetailsLists(
    run?.config.setup,
  );
  return {
    goal: runGoal(run) || 'Loading...',
    requirements,
    attributes,
    criteria,
    ...specRunLabels(run),
  };
}

function SpecFields({run}: {run: RunWithSummary | null}) {
  const {goal, requirements, attributes, criteria, title, tier, focus} =
    specDisplayValues(run);
  return (
    <>
      <p>
        <strong>Research Challenge:</strong> {goal}
      </p>
      <ReportList title="Focus Area" values={attributes} />
      <ReportList title="Preferences" values={requirements} />
      <ReportList title="Criteria" values={criteria} />
      {title && (
        <p>
          <strong>Title:</strong> {title}
        </p>
      )}
      <p>
        <strong>Run type:</strong> {tier}
      </p>
      <p>
        <strong>Focus:</strong> {focus}
      </p>
    </>
  );
}

export function RunSpecificationsView({
  run,
  safety,
  onSafetyChanged,
}: {
  run: RunWithSummary | null;
  safety: SafetyDecision[];
  onSafetyChanged: () => void;
}) {
  return (
    <ReportDocument
      title="Run Specifications"
      className="cosci-run-specifications"
    >
      <SpecFields run={run} />

      <SafetyReviewSection decisions={safety} />
      {run && !isTerminalStatus(run.status) && (
        <PrivateCorpusUpload runId={run.id} onChanged={onSafetyChanged} />
      )}
    </ReportDocument>
  );
}

interface UploadCallbacks {
  setBusy: (busy: boolean) => void;
  setStatus: (status: string | null) => void;
  onChanged: () => void;
}

async function uploadCorpusFile(
  event: ChangeEvent<HTMLInputElement>,
  runId: string | undefined,
  callbacks: UploadCallbacks,
) {
  const file = event.target.files?.[0];
  event.target.value = '';
  if (!file || !runId) return;
  callbacks.setBusy(true);
  callbacks.setStatus(null);
  try {
    const result = await uploadRunDocument(runId, file);
    callbacks.setStatus(
      `${file.name} indexed (${result.byte_size.toLocaleString()} bytes).`,
    );
    callbacks.onChanged();
  } catch (error) {
    callbacks.setStatus(capitalizeTerm(errorMessage(error)));
  } finally {
    callbacks.setBusy(false);
  }
}

function PrivateCorpusUpload({
  runId,
  onChanged,
}: {
  runId: string | undefined;
  onChanged: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<string | null>(null);

  const upload = (event: ChangeEvent<HTMLInputElement>) =>
    uploadCorpusFile(event, runId, {setBusy, setStatus, onChanged});

  return (
    <section className="mt-8 border-t border-cosci-border pt-5">
      <h3 className={REPORT_H3_CLASSES}>Private research sources</h3>
      <p>
        Upload a PDF, image, text, Markdown, CSV, or JSON document. It remains
        scoped to this run and is indexed for subsequent scientific tasks.
      </p>
      <label className="mt-3 inline-flex cursor-pointer rounded-full border border-cosci-border px-4 py-2 text-sm hover:bg-cosci-hover has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-th-ring">
        {busy ? 'Indexing…' : 'Upload document'}
        <input
          type="file"
          className="sr-only"
          accept={DOCUMENT_ACCEPT}
          disabled={busy || !runId}
          onChange={event => void upload(event)}
        />
      </label>
      {status && (
        <p role="status" className="ui-motion-enter mt-2 text-sm">
          {status}
        </p>
      )}
    </section>
  );
}

// A report that passes carries no reason of its own.
function summaryText(summary: SafetyDecision): string {
  if (summary.reason.trim()) return summary.reason;
  return summary.decision === 'allow'
    ? 'The final report passed the safety check.'
    : 'No reason was recorded.';
}

// Audit human-review decisions only; approval stays an API operation because
// it releases held content and resumes work.
function SafetyReviewSection({decisions}: {decisions: SafetyDecision[]}) {
  const summary = decisions
    .filter(decision => decision.stage === 'final')
    .at(-1);
  const reviewable = decisions.filter(
    decision => decision.requires_review && decision.id !== summary?.id,
  );
  if (!summary && !reviewable.length) return null;

  return (
    <section className="mt-8 border-t border-cosci-border pt-5">
      <h3 className={REPORT_H3_CLASSES}>Safety audit</h3>
      {summary && <p className="mb-5">{summaryText(summary)}</p>}
      {reviewable.map(decision => (
        <div key={decision.id} className="mb-5">
          {decision.stage === 'hypothesis' && decision.decision === 'hold' ? (
            <p>
              <strong>Held for review:</strong> {decision.reason}
            </p>
          ) : (
            <p>
              <strong>{decision.stage}:</strong>{' '}
              {decision.category
                ? `${decision.category} — ${decision.reason}`
                : decision.reason}
            </p>
          )}
          {decision.resolution ? (
            <p>Resolution: {decision.resolution}</p>
          ) : null}
        </div>
      ))}
    </section>
  );
}
