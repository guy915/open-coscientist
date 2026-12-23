import {beforeEach, expect, it, vi} from 'vitest';
import type {FormEvent} from 'react';
import {addInterviewTurn, getInterview} from '@/shared/api/runs';
import type {Interview} from '@/shared/api/runs';
import {buildChatHandlers} from './chat_session_handlers';
import {applyInterview} from './chat_session_transcript';
import {sessionRuntime} from './session_test_helpers';

vi.mock('@/shared/api/runs', async importActual => ({
  ...(await importActual<typeof import('@/shared/api/runs')>()),
  addInterviewTurn: vi.fn(),
  getInterview: vi.fn(),
}));

const plan = {
  id: 'chat-1',
  status: 'completed',
  fields: {
    research_challenge: 'Study senescence',
    focus_area: ['Chondrocytes'],
    preferences: ['In vitro'],
    lab_constraints: [],
    title: 'Senescence',
  },
  turns: [
    {id: 1, role: 'user', content: 'Study senescence', created_at: 1},
    {id: 2, role: 'agent', content: 'The plan is ready.', created_at: 2},
  ],
} as unknown as Interview;

const submitEvent = {
  preventDefault: vi.fn(),
} as unknown as FormEvent<HTMLFormElement>;

function runtimeWithPlan() {
  const runtime = sessionRuntime({});
  applyInterview(runtime.update, plan);
  runtime.update({input: 'Use human cells only'});
  return runtime;
}

beforeEach(() => vi.clearAllMocks());

it('keeps the plan message above a refinement while the Agent answers', async () => {
  const runtime = runtimeWithPlan();
  let shown: string[] = [];
  vi.mocked(addInterviewTurn).mockImplementation(async () => {
    expect(runtime.state.draft).toBeNull();
    shown = runtime.state.messages.map(entry => entry.content);
    return plan;
  });
  await buildChatHandlers(runtime).handleSubmit(submitEvent);
  expect(shown).toEqual([
    'Study senescence',
    'The plan is ready.',
    'Use human cells only',
  ]);
  expect(runtime.state.draft?.intro).toBe('The plan is ready.');
});

it('restores the plan and the text when the refinement was not saved', async () => {
  const runtime = runtimeWithPlan();
  vi.mocked(addInterviewTurn).mockRejectedValue(new Error('offline'));
  vi.mocked(getInterview).mockResolvedValue(plan);
  await buildChatHandlers(runtime).handleSubmit(submitEvent);
  expect(runtime.state.draft?.intro).toBe('The plan is ready.');
  expect(runtime.state.input).toBe('Use human cells only');
  expect(runtime.state.messages.map(entry => entry.content)).toEqual([
    'Study senescence',
  ]);
});
