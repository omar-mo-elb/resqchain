# Instructions for AI coding agents

These rules apply to the whole repository. The same text is in `AGENTS.md` for tools that read that file instead.

## Source of truth

- **What to build:** `docs/BUILD_SPEC.md`. Read it fully before writing code. Follow its milestone order (section 18).
- **The maths:** `prototypes/resqchain_engine_prototype.py` (integrated engine) and `prototypes/batch_allocation_layer.py` (batch layer).
  - Port them; do not redesign them.
  - Never edit the prototype files themselves. They are the reference.
- **Expected numbers:** `prototypes/expected/*.json`. The parity tests in section 17 of the spec must reproduce them within ±1%.

## How to work

1. Build **one milestone at a time**.
2. At the end of each milestone, run the tests, then report three things: what you built, the test results, and anything you were unsure of.
3. Stop and ask the humans whenever a business rule is unclear. **Never invent compliance rules.** Infant-nutrition and medical-nutrition rules are placeholders until Nestlé's compliance team supplies them.
4. **Use synthetic data only.** Never add, scrape or guess real Nestlé data.
5. **The solver decides every number a user sees.** The LLM assistant may only call the engine's tools (spec section 11). It must never state a number that is not in a tool result.
6. **Python:** use 3.12 and pin `pulp==2.9.0`, because PuLP 3.x and 4.x changed the API. HiGHS is the default solver and OR-Tools is for scheduling and routing.
7. **Comments:** keep functions small and typed. Every model constraint gets a comment naming the business rule it enforces.
8. **Secrets:** never commit them. Use `.env` (already git-ignored) and document every variable in `.env.example`.

## Layout to create (spec section 5)

```
engine/   FastAPI service, templates, solvers, scanner, sensors, LLM assistant
web/      front end: the existing app's stack, or Next.js + TypeScript + Tailwind
docker-compose.yml   postgres, redis, mosquitto, api, worker, mqtt-ingest, simulator, web
```
