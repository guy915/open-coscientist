import type {RunAttribute, SafetyDecision} from '@/shared/api/runs';
import {attributeDisplayString} from '@/shared/lib/run_spec';
import {makeRunWithSummary} from '@/shared/testing/fixtures';
import {render, screen} from '@testing-library/react';
import {describe, expect, it, vi} from 'vitest';
import {RunSpecificationsView} from './run_detail_specifications';

describe('run detail specifications', () => {
  describe('attributeDisplayString', () => {
    it('passes a legacy free-prose string through unchanged', () => {
      expect(attributeDisplayString('Mechanistically specific')).toBe(
        'Mechanistically specific',
      );
    });

    it('renders a scaled axis with every anchor point', () => {
      const item: RunAttribute = {
        name: 'Mechanistic specificity',
        scale: {
          '1': 'Vague or hand-wavy mechanism',
          '3': 'Plausible mechanism with some unexplained steps',
          '5': 'Precise, causally complete mechanism',
        },
      };
      expect(attributeDisplayString(item)).toBe(
        'Mechanistic specificity: 1-5 scale (1: Vague or hand-wavy ' +
          'mechanism, 3: Plausible mechanism with some unexplained steps, ' +
          '5: Precise, causally complete mechanism)',
      );
    });

    it('renders a scaled axis that omits the midpoint anchor', () => {
      const item: RunAttribute = {
        name: 'Human Relevance',
        scale: {
          '1': 'Based purely on murine or non-liver models',
          '5': 'Strong basis in human liver data',
        },
      };
      expect(attributeDisplayString(item)).toBe(
        'Human Relevance: 1-5 scale (1: Based purely on murine or ' +
          'non-liver models, 5: Strong basis in human liver data)',
      );
    });
  });
});

it('lists the criteria and leaves out a title the run does not have', () => {
  const run = makeRunWithSummary({title: null});
  run.config.setup = {
    goal: 'Goal',
    requirements: [],
    attributes: [],
    criteria: ['novelty', {name: 'Cost', value: 'low'}],
    focus: 'balance',
    tier: 'standard',
  };
  render(
    <RunSpecificationsView run={run} safety={[]} onSafetyChanged={vi.fn()} />,
  );
  expect(screen.getByText('Novelty')).toBeInTheDocument();
  expect(screen.getByText('Cost: low')).toBeInTheDocument();
  expect(screen.queryByText('Title:')).toBeNull();
  expect(screen.queryByText(/provenance/i)).toBeNull();
});

it('states that the report passed when the safety check gave no reason', () => {
  render(
    <RunSpecificationsView
      run={makeRunWithSummary({})}
      safety={[
        {
          id: 1,
          stage: 'final',
          decision: 'allow',
          reason: '',
        } as SafetyDecision,
      ]}
      onSafetyChanged={vi.fn()}
    />,
  );
  expect(
    screen.getByText('The final report passed the safety check.'),
  ).toBeInTheDocument();
});
