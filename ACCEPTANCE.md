# Nifty 50 V1 acceptance status (written 2026-11-29 IST, after the live dry-run finished and the offline replay was verified)
Hypothetical simulated orders only. No broker, no real orders, no real money, no V2, no recurring activation. Not a profitability claim.

## 1. Built and locally verified (synthetic / fake-provider tests)
- 355 tests across 27 test modules, all passing (per-module runs aggregated, not one single run; logs in evidence/suite_all_modules.log and suite_summary.txt).
- Includes: durable qualification dir bound to manifest/policy/model/prompt hashes (fails closed on mismatch), completion-manifest recovery with real SIGKILL subprocess tests (research, proposal, commit, after-manifest), tamper and model-mismatch refusal, bounded 429/503 throttle handling (Retry-After honoured, no retry earlier than the server says, cooldown sends nothing), and authoritative evidence states (a source that was not OK can never be AVAILABLE).
- Reproducibility: the 355-test suite was re-run from a freshly unpacked copy of this package placed in a project directory with its own .venv/.uv-python (see README sandbox layout); result recorded in evidence/clean_unpack_suite_summary.txt. The sandbox tests need bubblewrap and that layout; in a bare unpack without it, 3 tests in tests/test_resume.py fail with a bwrap exec error (found and explained during packaging, an environment requirement, not a code difference).
- Residual window: a kill after the sandbox returns but before the supervisor writes the completion manifest still loses that result; a manifestless report is never adopted.

## 2. Observed live (OLD code, code hash 3472a5dbd42329c5, NOT the code in this package)
- Prospective dry-run for as_of 2026-11-27 on frozen inputs, shortlist BSE, ICICIBANK, KOTAKBANK, BHARTIARTL, ETERNAL, free NVIDIA endpoint, research by the agent graph, proposals through stance_bridge@v1.
- The sandbox restarted several times during the run (at least three observed after the first launch, plus the first attempt's interruption); it was resumed from external checkpoints each time as new recorded attempts (not exact resumes).
- All 5 names reached research (status CLAIMS_UNSUPPORTED = unsupported numbers recorded, non-blocking) and a proposal. ETERNAL's first attempt failed with a provider HTTP 429 (preserved as an error); a later attempt completed with 11 calls, all HTTP 200.
- Live proposals recorded in DB checkpoints: BSE, ICICIBANK, BHARTIARTL ABSTAIN; KOTAKBANK PROPOSE (valid, sma_crossover 50/200). ETERNAL's proposal row was not captured live.
- Run finished DONE with no risk decisions and no orders. KOTAKBANK PROPOSE produced no intent because the strategy entry signal was false on the decision day (last entry signal 2026-09-22); a PROPOSE is not a BUY signal.

## 3. Replayed, NOT observed live
- The live run's final DB commit was not captured (temp DB deleted at exit). replay_final.py (package root) replays the persisted research records and recorded model outputs through the real stance bridge and run_daily on the new code into an isolated persistent qualification DB (evidence/replay_qual_newcode.db, produced on the build machine from the same script and inputs), with no LLM and no network, from bundled frozen inputs (replay_inputs/frozen_inputs, hash-verified) with data fetch callbacks that raise. It was verified from a freshly unpacked copy of this package with socket creation disabled. Result: DONE, 5 proposals (KOTAKBANK PROPOSE, 4 ABSTAIN incl. ETERNAL), 0 decisions/orders. The four proposals with live rows match them. ETERNAL's ABSTAIN is replay-derived only.
- A second invocation resumed the same qual DB and returned ALREADY_DONE without repeating any stage (checks the new resume flag). A qual dir created before a code change was refused (inputs hash differs): this is the intended fail-closed behaviour, kept as v1_runs/replay_qualification_prefix_codehash locally, not shipped.
- evidence/replay_readback.json was produced by an earlier replay on a pre-correction code hash; its research_evidence_states field shows the legacy values. Use evidence_states_correction.json.
- Replay is evidence of the code path, not proof of live recovery or throttle behaviour under real failures.

## 4. Evidence correction (legacy originals unchanged)
- All 5 live research records carry legacy evidence_states fundamentals/news/sentiment = AVAILABLE and missing_sources [], which contradict their recorded source outcomes (news, fundamentals, social sentiment UNAVAILABLE; market OK). The new code derives states from source outcomes; evidence/evidence_states_correction.json shows legacy, recorded outcomes and corrected values side by side. Fundamentals/news/sentiment were therefore absent from every live research input; the live proposals rest on market data only.

## 5. Not observed / not claimed
- No live run on the new code; no live PROPOSE leading to an intent; no forward fill; no 60-session operation; no point-in-time research (as-of is a past session, data via Yahoo, not point-in-time).
- Governor staleness is 1 session; next forward session is Monday 2026-11-30 (not a deadline; abstention valid).

## 6. Recommendation
Ready for a supervised prospective dry-run on this code for the 2026-11-30 session onward, no real money, no V2, no recurring activation, no broker. Treat the 60-session operational target as future observation, not as met.
