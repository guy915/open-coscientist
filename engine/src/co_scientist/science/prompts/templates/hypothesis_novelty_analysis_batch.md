# Analyze Papers for Hypothesis Novelty Assessment

You are analyzing several research papers to assess whether a proposed hypothesis is novel compared to existing work. Analyze each paper on its own evidence; do not merge papers or carry a finding from one paper into another's analysis.

## Hypothesis to Validate
{{hypothesis_text}}

## Papers
{{paper_evidence}}

---

## Your Task

For every paper above, determine how it relates to the proposed hypothesis and whether the hypothesis remains novel.

### Analysis Areas

1. `methods_used`: What specific methods, techniques, or approaches does the paper use, and are they similar to or different from what the hypothesis proposes?
2. `populations_studied`: What populations, samples, or contexts does the paper study, and does it cover the same scope?
3. `mechanisms_investigated`: What biological mechanisms, targets, or pathways does the paper investigate, and does it address the same mechanisms?
4. `key_findings`: What are the main findings, and do they already answer what the hypothesis proposes to investigate?
5. `stated_limitations`: What limitations or gaps do the authors explicitly mention, and could the hypothesis address them?
6. `future_work_suggested`: What future directions do the authors suggest, and does the hypothesis align with or go beyond them?
7. `novelty_assessment`: How does the hypothesis compare to this paper?
- **overlapping**: Hypothesis is similar or already covered.
- **complementary**: Hypothesis extends this work in a new direction.
- **orthogonal**: Hypothesis is different (different method/population/mechanism).
- **addresses_gaps**: Hypothesis directly addresses limitations mentioned.
8. `overlap_explanation`: Detailed explanation of how the hypothesis compares to this paper.

## Response Format

Return a JSON object with one entry in `analyses` per paper, each carrying the paper's number as `paper_index`:

```json
{{
    "analyses": [
        {{
            "paper_index": 1,
            "methods_used": "...",
            "populations_studied": "...",
            "mechanisms_investigated": "...",
            "key_findings": "...",
            "stated_limitations": "...",
            "future_work_suggested": "...",
            "novelty_assessment": "overlapping | complementary | orthogonal | addresses_gaps",
            "overlap_explanation": "..."
        }}
    ]
}}
```

**Text formatting guidelines:**
- Use standard scientific notation and symbols (Greek letters like τ, β, α, mathematical operators like ≥, ≤, ±)
- Do NOT use LaTeX commands (e.g., use 'τ' not '\tau', use '≥' not '\geq')
- Avoid decorative formatting, repeated special characters, or fancy text styling
- Prefer concise plain text when it communicates the idea equally well
