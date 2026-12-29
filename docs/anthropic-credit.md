# Subscriber API credit

Two paid slots stand behind the free OpenRouter route: `openai/gpt-6-luna` at the
OpenAI Responses API and `anthropic/claude-haiku-5-5` at the direct Messages API.
Both cost the same per token. BYOK stays separate.

Each slot is paid by the monthly API credit of a subscription, and the
subscription that carries credit can change from month to month. Nobody tells the
app which one it is:

- Calls use one paid provider until it says its credit is gone, then the other.
  That refused call moves on at once, costs nothing and releases its reservation.
- The provider that ran out last goes last. So calls return to it only when the
  other one runs out as well. With both funded, one is used up first.
- An empty provider is asked again at most once an hour, and only when no other
  paid provider takes the call before it.
- A run stays on the paid provider it moved to while that one has credit.

`platform/llm/admission/credit.py::open_paid_slots` holds this rule. A spend or
usage limit set at the provider and a revoked key close a slot in the same way.
A plain rate limit moves only its own call.

Set `OPENAI_API_KEY` and `ANTHROPIC_API_KEY` on the API service only. Claim the
credits of each subscription and link the organization that owns the key.
All keys of an organization share the provider balance. Keep auto-recharge off at
both providers, or an empty balance buys more instead of moving calls on.

`OPENAI_MONTHLY_CREDIT_USD` and `ANTHROPIC_MONTHLY_CREDIT_USD` default to `100`.
`ANTHROPIC_BILLING_RESET_DAY` defaults to `7` and starts the month of both ledgers;
boundaries use UTC calendar dates. The ledger month is a spend cap, not the
subscription's renewal date, which moves when a subscription is restarted.
Unused credit does not roll over. The application's remaining allowance is its own ledger value,
not a live provider balance. Other organization usage can exhaust credit sooner.

Admission includes real spend plus all outstanding reservations and stops at
95% of the configured credit. The ledger shares admission's short durable transaction
with global, client, host and app limits. Those limits are unchanged. For Haiku,
input uses the planned model's free `count_tokens` endpoint and the existing byte bound.
The metadata request has a separate provider rate limit; include it in the live
check's request allocation. No writer covers a count or Messages request.

Reject a counted prompt above 100,000 tokens before sending Messages; Haiku
bills it at five times the input rate. Luna takes that call when it has credit,
since it changes price only above 272,000 tokens and then only doubles the input
rate; the next call returns to Haiku. Counts are
provider estimates with small possible differences from billed usage. Reserve
at the higher price tier, with the full cache-write rate and output allowance;
settle the actual tier and cache buckets using saved prices. Inclusive prompt
usage contains ordinary input, cache reads and cache writes. Price each once.
Thinking is already part of output usage, not a second charge.
Settlement also records whether the provider refused the call, on the credit
ledger, for every physical call role; `NULL` means not measured.
The private spend view counts them per role. No prompt, header or error body is kept.

Every Haiku call uses effort low. A call reasons (adaptive thinking) where its role
reasons, and sends disabled thinking otherwise. Sampling parameters are omitted.
Per-call-role output ceilings are 8,192, 16,384 or 32,768 tokens. Short app text
calls (titles, restatements, announcements) ask for the thinking floor, so their
ceiling is the role's; an answer-sized budget ends in `output_cap`. An attempt cannot
raise these ceilings or select another model through an SDK alias or fallback.

Luna gets the role's own effort (none, low or medium, see
[LLM roles](llm-roles.md)) and `store: false`, so OpenAI does not keep its answers
as stored responses. The pinned SDK does not report OpenAI's cache writes or that
an answer was cut off. The ledger therefore prices every prompt token that was not
read from the cache as written, and an answer that fills its output budget moves
on as cut off.
The five-minute cache rules are in [Prompt caching](llm-caching.md).

These errors close a slot for one hour: Anthropic's low-credit message, billing
error or Console usage limit (HTTP 400, "reached your specified API usage limits",
or "workspace API usage limits"); OpenAI's HTTP 429 with `credit_balance_exhausted`
or an organization, project or key spend limit; HTTP 402; and a refused key. When
that leaves no paid slot, a pause on the free route ends at once. Caller BYOK
errors cannot disable shared credit. Other failed calls, missing priced usage and
interrupted streams keep their full reservations across restart and reset.
Settlement is atomic and idempotent. A settlement failure blocks further calls on
that provider's credit rather than release unconfirmed spend. No credit row is erased with a run.

A refusal is billed from any returned usage and counted by call type, and moves
the call to the other paid slot. There is no server-side fallback. No measured refusal rate or cache saving is
available from hermetic tests. Effort changes only after paired quality
results by call type. Message Batches are not implemented. The provider offers
a 50% discount for offline batches; live runs never use them.

OpenAI sources checked 29 December 2026:

- [GPT-6 Luna](https://developers.openai.com/api/docs/models/gpt-6-luna.md)
- [API credits for ChatGPT subscribers](https://developers.openai.com/api/docs/guides/chatgpt-api-credits)
- [Error codes](https://developers.openai.com/api/docs/guides/error-codes)
- [Prompt caching](https://developers.openai.com/api/docs/guides/prompt-caching)

Anthropic sources checked 8 October 2026:

- [Haiku 5.5](https://platform.claude.com/docs/en/models/haiku-5-5/overview)
- [Own token counts](https://platform.claude.com/docs/en/build-with-claude/token-counting)
- [Subscriber API credit](https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers)
- [Refusals](https://platform.claude.com/docs/en/build-with-claude/refusals-and-fallback)
- [Message Batches](https://platform.claude.com/docs/en/build-with-claude/batch-processing)
