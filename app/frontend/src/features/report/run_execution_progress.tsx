import type {Run} from '@/shared/api/runs';
import {phaseTitle} from './run_detail_activity_log';

function activeTaskLabel(run: Run): string {
  const activeTask = run.execution_progress?.active_task;
  if (activeTask) return taskTitle(activeTask);
  if (run.latest_stage) return taskTitle(run.latest_stage);
  return 'Waiting for Supervisor allocation';
}

function committedTaskCounts(run: Run): {
  completed: number;
  total: number;
  queued: number;
} | null {
  const progress = run.execution_progress;
  if (!progress?.determinate) return null;
  return {
    completed: progress.completed_tasks,
    total: progress.total_tasks,
    queued: progress.queued_tasks,
  };
}

// Only show determinate queue progress; an uncommitted task budget cannot
// justify a progress fraction.
export function RunExecutionProgress({run}: {run: Run}) {
  const activeTask = activeTaskLabel(run);
  const counts = committedTaskCounts(run);

  return (
    <section
      className="mt-4"
      aria-label="Run execution progress"
      role="status"
      aria-live="polite"
      aria-atomic="true"
    >
      <strong className="block text-xs font-medium text-cosci-fg">
        {activeTask}
      </strong>
      {counts ? (
        <p className="mt-2 text-xs text-cosci-muted">
          {counts.completed} of {counts.total} committed tasks complete ·{' '}
          {counts.queued} queued
        </p>
      ) : null}
    </section>
  );
}

// Queue names carry their executor ("engine.ranking"); readers see the same
// wording as the activity log.
function taskTitle(value: string): string {
  return phaseTitle(value.replace(/^engine\./, ''));
}
