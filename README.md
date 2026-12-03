# ResQChain

**One engine that runs the whole business, and holds in a crisis.**

ResQChain is a solver-first decision engine for FMCG companies in Qatar and the GCC. It builds one optimisation model of the whole company: production, imports, warehouses, trucks, prices, promotions, labour and cash. Every department works from the same plan. The engine also scans itself for weak points, and re-plans in under a second when a supply shock hits, with people-first rules that keep safe, affordable food reaching people.

The first version is designed around Nestlé Qatar's eight departments: Commercial Development, Finance, Supply Chain, HR, Sales, A&P, Water Treatment & Bottling, and Medical Delegation.

> All data in this repo is synthetic. No Nestlé data is used.

## What's in this repo

| Path | What it is |
|---|---|
| `docs/BUILD_SPEC.md` | **The build specification.** Hand this to the AI coder. |
| `CLAUDE.md` / `AGENTS.md` | Standing instructions that AI coding tools read automatically |
| `prototypes/resqchain_engine_prototype.py` | Working integrated engine: whole-business model, weak-point scanner, shock modes |
| `prototypes/batch_allocation_layer.py` | Working execution layer: near-expiry and heat-exposed batch allocation |
| `prototypes/expected/` | Verified prototype outputs that the app must reproduce (parity tests) |
| `tests/test_prototype_parity.py` | Checks that the prototypes still produce the expected numbers |
| `docs/ResQChain_Business_Plan.pdf` | Business plan |
| `media/` | Explainer videos |
| `engine/` | Python back end. Empty until the AI coder builds it (milestone M0). |
| `web/` | Front end. Empty until the AI coder builds it, or replaced by the existing market-intelligence app. |

Pitch deck: [ResQChain investor deck](https://claude.ai/artifact/CQXhXo4SuoBVi1THiVHV1D) (private link)

## Run the prototypes

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python prototypes/resqchain_engine_prototype.py   # base plan, weak-point scan, Hormuz test (about 10 s)
python prototypes/batch_allocation_layer.py       # batch-level allocation and disruption re-plan
pytest -q                                         # parity checks
```

## Build the app with an AI coder

1. Open this repo in Claude Code, Cursor or a similar tool. Each reads `CLAUDE.md` or `AGENTS.md` on its own.
2. Give it this prompt:
   > Read `docs/BUILD_SPEC.md` and build milestone M0. Stop when its tests pass and summarise what you built.
3. Review the work, then ask for the next milestone (M1, M1b, M2 and so on). Build one milestone at a time.

To add the engine to the existing *Consumer & Market Intelligence* app instead, put that app's code in `web/`, or point the coder to its repo. The spec explains how to add the "Decision Engine" tab.

## Key results from the prototype (synthetic data)

- **Biggest bottleneck:** the delivery fleet. 10% more trucks is worth about QAR 0.33M over 8 weeks.
- **Single point of failure:** bottling line 1, with about QAR 5.5M at risk.
- **Four-week Hormuz closure:** people-first re-planning delivers 84% of essential need at normal prices. Neighbourhood groceries get 77% of their need, against 54% under standard rules. That costs 0.9% of contribution.
