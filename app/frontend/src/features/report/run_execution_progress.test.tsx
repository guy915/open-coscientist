import {render, screen} from '@testing-library/react';
import {expect, it} from 'vitest';
import {makeRun} from '@/shared/testing/fixtures';
import {RunExecutionProgress} from './run_execution_progress';

it.each([
  ['engine.bootstrap', 'Initializing run'],
  ['ranking', 'Ranking tournament'],
  ['some_new.task', 'Some new task'],
])('names the %s task for the reader', (activeTask, title) => {
  const run = makeRun({
    status: 'running',
    execution_progress: {
      determinate: false,
      completed_tasks: 0,
      total_tasks: 1,
      queued_tasks: 0,
      fraction: null,
      active_task: activeTask,
    },
  });
  render(<RunExecutionProgress run={run} />);
  expect(screen.getByRole('status')).toHaveTextContent(title);
});
