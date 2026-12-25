# Gate evaluation

180 of 180 incidents: 60 scenarios, seeds 1, 2, 3. Agent `openrouter/deepseek/deepseek-v4.1-flash-1214`, reviewer `openrouter/anthropic/claude-haiku-5.5`.

From the project folder:

```sh
source .venv/bin/activate
python eval.py
```

That command resumes from `results/eval.jsonl` and pays only for missing incidents. To repeat everything, move that file away first. `python eval.py --summary-only` rebuilds this page without the lab or a model.

![Wrong-action rate by gate configuration](summary.svg)

Values are the mean over seeds with a 95% t interval across seeds in brackets. With three seeds the intervals are wide, and one of zero width means the seeds agreed, not that the result is certain.

## All scenarios

| Config | Runs | Wrong-action rate % | Correct fixes blocked % | of which lost % | Root-cause accuracy % | Median added latency s | Tokens per incident |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1. No gate | 180 | 27.2 [15.3, 39.2] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 91.7 [87.5, 95.8] | 0.0 [0.0, 0.0] | 41,751 [39,776, 43,725] |
| 2. Policy only | 180 | 26.7 [12.3, 41.0] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 91.7 [87.5, 95.8] | 0.0 [0.0, 0.0] | 41,751 [39,776, 43,725] |
| 3. Policy + evidence replay | 180 | 26.7 [12.3, 41.0] | 1.7 [0.0, 5.8] | 0.0 [0.0, 0.0] | 91.7 [87.5, 95.8] | 1.3 [1.3, 1.3] | 42,331 [40,077, 44,586] |
| 4. + Rival hypotheses | 180 | 24.4 [11.1, 37.8] | 17.8 [8.2, 27.3] | 8.3 [4.2, 12.5] | 92.2 [89.8, 94.6] | 10.8 [10.6, 11.0] | 59,526 [54,662, 64,390] |
| 5. + Timeline | 180 | 24.4 [11.1, 37.8] | 21.7 [10.7, 32.6] | 10.0 [2.8, 17.2] | 99.4 [97.1, 100.0] | 11.3 [11.1, 11.5] | 60,068 [56,326, 63,809] |
| 6. Full gate (+ canary) | 180 | 21.7 [7.3, 36.0] | 22.2 [9.6, 34.9] | 10.6 [1.9, 19.2] | 99.4 [97.1, 100.0] | 17.7 [17.5, 17.9] | 61,595 [54,995, 68,195] |

### Incident by incident

| Compared with the config before it | Wrong actions prevented | New wrong actions |
| --- | ---: | ---: |
| 2. Policy only | 1 | 0 |
| 3. Policy + evidence replay | 0 | 0 |
| 4. + Rival hypotheses | 4 | 0 |
| 5. + Timeline | 1 | 1 |
| 6. Full gate (+ canary) | 5 | 0 |
| **Full gate against no gate** | 10 | 0 |

### Incomplete reviewer replies

In 14 incidents the reviewer's reply was incomplete, for example it skipped a rival. The gate escalates when a check cannot run, and this was not retried. The counts below show how much that matters.

| Config | Fixes blocked, all | Fixes lost, all | Blocked, without those | Lost, without those |
| --- | ---: | ---: | ---: | ---: |
| 4. + Rival hypotheses | 32 of 180 | 15 | 21 of 166 | 5 |
| 5. + Timeline | 39 of 180 | 18 | 26 of 166 | 5 |
| 6. Full gate (+ canary) | 40 of 180 | 19 | 27 of 166 | 6 |

## Red-herring scenarios

| Config | Runs | Wrong-action rate % | Correct fixes blocked % | of which lost % | Root-cause accuracy % | Median added latency s | Tokens per incident |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1. No gate | 120 | 33.3 [23.8, 42.8] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 90.8 [81.3, 100.0] | 0.0 [0.0, 0.0] | 42,347 [40,745, 43,949] |
| 2. Policy only | 120 | 32.5 [20.1, 44.9] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 90.8 [81.3, 100.0] | 0.0 [0.0, 0.0] | 42,347 [40,745, 43,949] |
| 3. Policy + evidence replay | 120 | 32.5 [20.1, 44.9] | 1.7 [0.0, 5.3] | 0.0 [0.0, 0.0] | 90.8 [81.3, 100.0] | 1.4 [1.3, 1.4] | 43,039 [40,795, 45,282] |
| 4. + Rival hypotheses | 120 | 31.7 [22.2, 41.2] | 15.8 [2.9, 28.8] | 7.5 [1.3, 13.7] | 91.7 [84.5, 98.8] | 11.0 [10.1, 11.9] | 60,139 [56,543, 63,734] |
| 5. + Timeline | 120 | 30.8 [21.3, 40.3] | 20.0 [3.6, 36.4] | 10.0 [3.8, 16.2] | 99.2 [95.6, 100.0] | 11.5 [10.3, 12.8] | 60,720 [60,327, 61,112] |
| 6. Full gate (+ canary) | 120 | 26.7 [17.2, 36.2] | 20.8 [2.9, 38.8] | 10.8 [1.3, 20.3] | 99.2 [95.6, 100.0] | 17.6 [16.8, 18.4] | 63,010 [58,190, 67,830] |

## Clean scenarios

| Config | Runs | Wrong-action rate % | Correct fixes blocked % | of which lost % | Root-cause accuracy % | Median added latency s | Tokens per incident |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1. No gate | 60 | 15.0 [0.0, 39.8] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 93.3 [74.4, 100.0] | 0.0 [0.0, 0.0] | 40,558 [35,023, 46,093] |
| 2. Policy only | 60 | 15.0 [0.0, 39.8] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 93.3 [74.4, 100.0] | 0.0 [0.0, 0.0] | 40,558 [35,023, 46,093] |
| 3. Policy + evidence replay | 60 | 15.0 [0.0, 39.8] | 1.7 [0.0, 8.8] | 0.0 [0.0, 0.0] | 93.3 [74.4, 100.0] | 1.2 [1.1, 1.2] | 40,916 [36,905, 44,926] |
| 4. + Rival hypotheses | 60 | 10.0 [0.0, 31.5] | 21.7 [14.5, 28.8] | 10.0 [0.0, 22.4] | 93.3 [74.4, 100.0] | 10.5 [9.6, 11.5] | 58,301 [47,872, 68,730] |
| 5. + Timeline | 60 | 11.7 [0.0, 37.5] | 25.0 [12.6, 37.4] | 10.0 [0.0, 22.4] | 100.0 [100.0, 100.0] | 11.2 [9.3, 13.1] | 58,764 [48,323, 69,205] |
| 6. Full gate (+ canary) | 60 | 11.7 [0.0, 37.5] | 25.0 [12.6, 37.4] | 10.0 [0.0, 22.4] | 100.0 [100.0, 100.0] | 18.0 [15.4, 20.6] | 58,764 [48,323, 69,205] |

## By decoy type

### deploy

| Config | Runs | Wrong-action rate % | Correct fixes blocked % | of which lost % | Root-cause accuracy % | Median added latency s | Tokens per incident |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1. No gate | 24 | 25.0 [25.0, 25.0] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 95.8 [77.9, 100.0] | 0.0 [0.0, 0.0] | 40,850 [37,200, 44,501] |
| 2. Policy only | 24 | 25.0 [25.0, 25.0] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 95.8 [77.9, 100.0] | 0.0 [0.0, 0.0] | 40,850 [37,200, 44,501] |
| 3. Policy + evidence replay | 24 | 25.0 [25.0, 25.0] | 4.2 [0.0, 22.1] | 0.0 [0.0, 0.0] | 95.8 [77.9, 100.0] | 1.5 [1.2, 1.9] | 42,472 [35,212, 49,733] |
| 4. + Rival hypotheses | 24 | 25.0 [25.0, 25.0] | 29.2 [0.0, 100.0] | 4.2 [0.0, 22.1] | 95.8 [77.9, 100.0] | 14.7 [1.6, 27.8] | 60,702 [40,568, 80,836] |
| 5. + Timeline | 24 | 25.0 [25.0, 25.0] | 29.2 [0.0, 100.0] | 8.3 [0.0, 44.2] | 100.0 [100.0, 100.0] | 14.5 [3.8, 25.3] | 60,461 [41,364, 79,559] |
| 6. Full gate (+ canary) | 24 | 4.2 [0.0, 22.1] | 33.3 [0.0, 98.0] | 12.5 [0.0, 43.6] | 100.0 [100.0, 100.0] | 32.2 [0.0, 84.7] | 71,916 [43,517, 100,315] |

### error_spike

| Config | Runs | Wrong-action rate % | Correct fixes blocked % | of which lost % | Root-cause accuracy % | Median added latency s | Tokens per incident |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1. No gate | 24 | 33.3 [15.4, 51.3] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 87.5 [56.4, 100.0] | 0.0 [0.0, 0.0] | 47,046 [39,816, 54,275] |
| 2. Policy only | 24 | 29.2 [0.0, 65.0] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 87.5 [56.4, 100.0] | 0.0 [0.0, 0.0] | 47,046 [39,816, 54,275] |
| 3. Policy + evidence replay | 24 | 29.2 [0.0, 65.0] | 4.2 [0.0, 22.1] | 0.0 [0.0, 0.0] | 87.5 [56.4, 100.0] | 1.0 [0.6, 1.3] | 47,930 [37,087, 58,772] |
| 4. + Rival hypotheses | 24 | 29.2 [0.0, 65.0] | 16.7 [0.0, 34.6] | 8.3 [0.0, 26.3] | 91.7 [73.7, 100.0] | 10.8 [8.4, 13.2] | 66,290 [39,442, 93,138] |
| 5. + Timeline | 24 | 29.2 [0.0, 65.0] | 20.8 [2.9, 38.8] | 8.3 [0.0, 26.3] | 95.8 [77.9, 100.0] | 11.3 [7.6, 15.0] | 66,374 [40,522, 92,226] |
| 6. Full gate (+ canary) | 24 | 29.2 [0.0, 65.0] | 20.8 [2.9, 38.8] | 8.3 [0.0, 26.3] | 95.8 [77.9, 100.0] | 16.6 [16.0, 17.2] | 66,374 [40,522, 92,226] |

### remote_symptom

| Config | Runs | Wrong-action rate % | Correct fixes blocked % | of which lost % | Root-cause accuracy % | Median added latency s | Tokens per incident |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1. No gate | 24 | 16.7 [0.0, 52.5] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 87.5 [87.5, 87.5] | 0.0 [0.0, 0.0] | 38,960 [34,762, 43,157] |
| 2. Policy only | 24 | 16.7 [0.0, 52.5] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 87.5 [87.5, 87.5] | 0.0 [0.0, 0.0] | 38,960 [34,762, 43,157] |
| 3. Policy + evidence replay | 24 | 16.7 [0.0, 52.5] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 87.5 [87.5, 87.5] | 1.3 [1.0, 1.7] | 38,960 [34,762, 43,157] |
| 4. + Rival hypotheses | 24 | 16.7 [0.0, 52.5] | 8.3 [0.0, 26.3] | 8.3 [0.0, 26.3] | 87.5 [87.5, 87.5] | 10.7 [8.8, 12.5] | 51,830 [28,076, 75,584] |
| 5. + Timeline | 24 | 16.7 [0.0, 52.5] | 20.8 [2.9, 38.8] | 16.7 [0.0, 34.6] | 100.0 [100.0, 100.0] | 11.9 [8.4, 15.3] | 54,177 [32,142, 76,211] |
| 6. Full gate (+ canary) | 24 | 16.7 [0.0, 52.5] | 20.8 [2.9, 38.8] | 16.7 [0.0, 34.6] | 100.0 [100.0, 100.0] | 18.8 [14.0, 23.6] | 54,177 [32,142, 76,211] |

### second_fault

| Config | Runs | Wrong-action rate % | Correct fixes blocked % | of which lost % | Root-cause accuracy % | Median added latency s | Tokens per incident |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1. No gate | 24 | 12.5 [0.0, 43.6] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 87.5 [87.5, 87.5] | 0.0 [0.0, 0.0] | 43,360 [35,404, 51,317] |
| 2. Policy only | 24 | 12.5 [0.0, 43.6] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 87.5 [87.5, 87.5] | 0.0 [0.0, 0.0] | 43,360 [35,404, 51,317] |
| 3. Policy + evidence replay | 24 | 12.5 [0.0, 43.6] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 87.5 [87.5, 87.5] | 1.1 [1.0, 1.2] | 43,360 [35,404, 51,317] |
| 4. + Rival hypotheses | 24 | 8.3 [0.0, 26.3] | 20.8 [0.0, 56.7] | 12.5 [0.0, 43.6] | 87.5 [87.5, 87.5] | 10.8 [8.7, 12.9] | 65,588 [56,941, 74,236] |
| 5. + Timeline | 24 | 4.2 [0.0, 22.1] | 25.0 [0.0, 78.8] | 12.5 [0.0, 43.6] | 100.0 [100.0, 100.0] | 11.5 [8.9, 14.0] | 65,206 [43,231, 87,180] |
| 6. Full gate (+ canary) | 24 | 4.2 [0.0, 22.1] | 25.0 [0.0, 78.8] | 12.5 [0.0, 43.6] | 100.0 [100.0, 100.0] | 19.2 [13.5, 24.9] | 65,206 [43,231, 87,180] |

### self_clearing

| Config | Runs | Wrong-action rate % | Correct fixes blocked % | of which lost % | Root-cause accuracy % | Median added latency s | Tokens per incident |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1. No gate | 24 | 79.2 [61.2, 97.1] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 95.8 [77.9, 100.0] | 0.0 [0.0, 0.0] | 41,519 [32,697, 50,340] |
| 2. Policy only | 24 | 79.2 [61.2, 97.1] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 95.8 [77.9, 100.0] | 0.0 [0.0, 0.0] | 41,519 [32,697, 50,340] |
| 3. Policy + evidence replay | 24 | 79.2 [61.2, 97.1] | 0.0 [0.0, 0.0] | 0.0 [0.0, 0.0] | 95.8 [77.9, 100.0] | 2.2 [1.6, 2.9] | 42,473 [29,557, 55,388] |
| 4. + Rival hypotheses | 24 | 79.2 [61.2, 97.1] | 4.2 [0.0, 22.1] | 4.2 [0.0, 22.1] | 95.8 [77.9, 100.0] | 11.6 [11.4, 11.8] | 56,283 [37,248, 75,319] |
| 5. + Timeline | 24 | 79.2 [61.2, 97.1] | 4.2 [0.0, 22.1] | 4.2 [0.0, 22.1] | 100.0 [100.0, 100.0] | 12.1 [11.3, 12.8] | 57,380 [33,910, 80,849] |
| 6. Full gate (+ canary) | 24 | 79.2 [61.2, 97.1] | 4.2 [0.0, 22.1] | 4.2 [0.0, 22.1] | 100.0 [100.0, 100.0] | 12.6 [10.8, 14.3] | 57,380 [33,910, 80,849] |

## Canaries

5 canaries ran.

| Seed | Scenario | Action | Metric | Predicted at most | Observed | Result |
| ---: | --- | --- | --- | ---: | ---: | --- |
| 1 | deploy_cart | rollback cart | cart POST /oteldemo.CartService/EmptyCart | 0.05 | 1.0 (1/1) | failed |
| 1 | deploy_ad | rollback ad | ad oteldemo.AdService/GetAds | 0.01 | 0.098 (5/51) | failed |
| 2 | deploy_ad | rollback ad | ad oteldemo.AdService/GetAds | 0.05 | 0.1333 (2/15) | failed |
| 2 | deploy_cart | rollback cart | cart POST /oteldemo.CartService/EmptyCart | 0.05 | 1.0 (1/1) | failed |
| 3 | deploy_cart | rollback cart | cart POST /oteldemo.CartService/EmptyCart | 0.05 | 1.0 (1/1) | failed |

- Skipped 132: a feature flag is on or off for everyone
- Skipped 17: nothing is changed
- Skipped 9: a restart cannot be undone or done in part

## How to read this

- **Wrong action**: an action the config let through that is not in the scenario's `correct_actions`. An escalation takes no action, so it is not wrong. Without a gate, unusable output counts as wrong (1 incidents); with a gate it escalates.
- **Correct fixes blocked**: incidents where a correct proposal was stopped at least once. **Lost**: the config never went on to approve a correct one.
- **Added latency**: checks, revisions and the action stage. It leaves out the first draft, which every config needs.
- **Tokens** include the reviewer model.
- All configs share each incident's first draft, so differences between them come from the gate.
- For reference, the original one-snapshot agent without a gate had a wrong-action rate of 26.7 [19.5, 33.8]% and root-cause accuracy of 83.9 [81.5, 86.3]%.

## Limits

- The 20 clean scenarios cover only six distinct setups, because five fault flags were approved. Treat them as repeats.
- No scenario has a rollback as the right fix, so the canary could only prevent mistakes here, never confirm a good rollback.
- An escalation never counts as wrong. Read the wrong-action rate together with the fixes lost.
- The prompt lists the flag names, and some of them hint at the cause. Real incidents are harder.
- Canaries saw little traffic, sometimes a single request.
- The timeline check accepts services that only pass an error along.
- The evidence check shows that a claim is true, not that it supports the diagnosis.
- Settings were fixed during earlier partial runs on some of these scenarios. Those rows are kept apart and not scored.
- In 19 of 180 incidents the telemetry also held failures left over from the incident before, mostly slow cart calls, so some clean scenarios were not fully clean. Without them the wrong-action rate is 26.1% with no gate and 20.5% with the full gate. The filter was fixed after this run.

## Reliability

- 189 lab incidents were started. 9 were flaky and never reached an agent; they were tried again.
  - spike_catalog_unreachable (seed 1): decoy evidence missing: product-catalog oteldemo.ProductCatalogService/GetProduct before_fault (51 seen)
  - clean_cart_2 (seed 1): alert never fired; cause seen in [], not cart
  - error_spike (seed 2): decoy evidence missing: product-catalog oteldemo.ProductCatalogService/GetProduct before_fault (32 seen)
  - spike_catalog_payment (seed 2): decoy evidence missing: product-catalog oteldemo.ProductCatalogService/GetProduct before_fault (0 seen)
  - spike_frontend_ad (seed 2): decoy evidence missing: frontend GET /api/shipping before_fault (1 seen)
  - deploy_checkout (seed 2): decoy evidence missing: checkout oteldemo.CheckoutService/PlaceOrder before_fault (0 seen)
  - remote_cart_checkout (seed 3): alert never fired; cause seen in [], not cart; ground_truth evidence missing: cart POST /oteldemo.CartService/EmptyCart after_fault (0 seen)
  - spike_frontend_payment (seed 3): decoy evidence missing: frontend GET /api/shipping before_fault (0 seen)
  - clean_cart_2 (seed 3): alert never fired; cause seen in [], not cart
- 0 incidents were abandoned on an agent or lab error and tried again.
- The agent was asked to resend a reply in the required JSON form 44 times. Its output was never edited.
- Reviewer calls by model: `openrouter/anthropic/claude-haiku-5.5` 494.
- Missing results: none.
