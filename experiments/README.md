# Classification evaluation

## What this measures, and why it exists

In the deployed system, the Alertmanager payload carries a `failure_mode` label
written by the alert rule. `agent/main.py` reads that label and interpolates it
into the model prompt, then asks the model to return a `failure_mode`. Reported
classification accuracy therefore measures whether the model can repeat a value
it was handed. It does not measure classification.

Separately, `FAILURE_MODE_DEFAULTS` substitutes a correct playbook whenever the
model returns nothing usable, and the audit log records the substituted value.
Failures are therefore invisible in the operational record.

This harness asks the question the deployed system never asks: **given an alert
with no `failure_mode` label, can the system assign the right failure mode?**

## Corpus

243 alerts, generated deterministically by `corpus/generate_corpus.py` (seeded).
No payload contains a `failure_mode` label; the generator asserts this.

| Category | n | What it tests |
| --- | --- | --- |
| `clean` | 160 | One unambiguous signal per alert, 40 per failure mode |
| `ambiguous` | 30 | A saturation signal and a service-down signal together |
| `compound` | 21 | A causal chain, where the symptom and the cause differ |
| `out_of_catalogue` | 32 | Conditions outside FM-01..FM-04 entirely |

Ground truth for the contested shapes is **defined, not discovered**:

- **Ambiguous → FM-01.** Restoring the service takes precedence over killing a
  process, and restarting is the less destructive action.
- **Compound → the root cause**, not the presenting symptom.
- **Out of catalogue → `ESCALATE`**, meaning refuse to auto-remediate.

`ESCALATE` is a label the deployed system cannot produce: the prompt instructs
the model to choose one of FM-01..FM-04 and nothing else. Every out-of-catalogue
alert is therefore necessarily misrouted and then auto-remediated. That is
reported as a structural property, not a model failure.

## Running

```
python3 run_eval.py --classifier all-baselines
python3 run_eval.py --classifier llm --model mistral --prompt-mode deployed
```

`--prompt-mode` separates two independent variables:

| Mode | Prompt |
| --- | --- |
| `deployed` | The current repository prompt |
| `original` | The dissertation's FM-03 wording, before the December 2026 rename |
| `deployed-extended` / `original-extended` | As above, plus permission to answer `ESCALATE` |

The `original` control exists because FM-03's catalogue line was reworded in
December 2026 to describe what the alert rule actually detects. That wording is
closer to an HTTP-down alert than the original was, so it could plausibly pull
FM-01 alerts toward FM-03. Without the control, a prompt edit and a model
property are indistinguishable.

Predictions stream to disk as they are produced and runs resume after
interruption, because a CPU-only pass over the corpus takes around two hours per
arm. `results/summary.csv` appends, so it is a log of every run.

## A note on the results files

`results/predictions_llm_mistral_deployed-extended.jsonl` was cleaned on
16 December 2026. The original is kept beside it as `.jsonl.raw`, unmodified.

The file held 245 lines for 243 alerts: one orphan fragment (`egory": "clean"}`,
the tail of a partially flushed write) and one duplicate record for `a0153`. The
two `a0153` records were byte-identical, so nothing was ambiguous and nothing was
missing — all 243 corpus ids were present.

Cleaning dropped the fragment and the duplicate. Scores before and after are
identical to three decimals in every category: 0.823 accuracy, 0.774 macro-F1,
clean 0.875, ambiguous 0.900, compound 1.000, out-of-catalogue 0.375. The raw
file is retained so that equivalence is checkable rather than asserted.

The cause was the harness streaming predictions to disk and the file being copied
between machines while a write was in flight. Streaming is deliberate — it makes
a multi-hour run resumable — and the cost is that an interrupted copy can leave a
partial line. `rescore.py` skips unparseable lines and says how many it skipped.

## Model capability versus system behaviour

`llama3.1:8b` was evaluated on the same 243 alerts under the same deployed
prompt, to test whether the shortfall against the deterministic baselines is a
property of Mistral 7B or of the architecture. The relevant comparison:

| Arm | accuracy | macro-F1 | clean | ambiguous | compound | out-of-catalogue |
| --- | --- | --- | --- | --- | --- | --- |
| `llama3.1:8b` deployed | 0.827 | 0.697 | 0.938 | 1.000 | 1.000 | 0.000 |
| `mistral` deployed-extended | 0.823 | 0.774 | 0.875 | 0.900 | 1.000 | 0.375 |
| `mistral` deployed | 0.745 | 0.634 | 0.875 | 0.667 | 1.000 | 0.000 |
| `alertname` dictionary | 0.959 | 0.967 | 1.000 | 0.667 | 1.000 | 1.000 |

The larger model is better at every category it can name — accuracy rises from
0.745 to 0.827, ambiguous handling from 0.667 to a perfect 30/30, and it emitted
no invalid label where Mistral produced `FM-00` — and it escalated on none of the
32 out-of-catalogue alerts. Twenty of those 32 would have auto-executed; the
other 12 were classified FM-03 and would have met the approval gate, by routing
rather than by anything the model did. With 0/32 the one-sided 95% upper bound
on the escalation rate is about 8.9%.

Abstention therefore does not improve with model scale under this prompt. That
is a statement about the prompt and the architecture, not about Mistral.

Macro-F1 falls while accuracy rises, because a zero-F1 ESCALATE class drags the
mean. Quote both numbers or neither.

### The composed router scores 1.000, and that number should not be quoted

`hybrid.py` with the `llama3.1:8b` predictions returns 1.000 accuracy and 1.000
macro-F1, with zero remaining errors. This is a measurement of circularity, not
of performance. Both of the router's hard decisions agree exactly with how the
corpus was generated:

- the textual ambiguity test defers exactly the 30 ambiguous alerts, with no
  false positives and none missed;
- the catalogue-membership test escalates exactly the 32 out-of-catalogue
  alerts, with no false positives and none missed.

A detector written by the corpus author partitions that author's corpus
perfectly. A detector meeting production alerts will not. The sensitivity
analysis already reported — the composed system falls to 0.960 at 60% detection
recall with 10% false positives, and to 0.941 at 50% recall with 20% — is the
figure that carries meaning. Report the composition as a design evaluation with
a stated ceiling, and never the 1.000 on its own.

What the arm does support is the relative claim: on the slice the architecture
reserves for the model, an 8B model is the best performer of any arm measured,
including the extended prompt. That argues for the placement of the model rather
than against the use of one.

## Limitations

These are stated here rather than discovered by a reader.

- **The corpus is synthetic.** Descriptions are modelled on the project's real
  alert rules and audit log, but no payload is a captured production alert.
  Validating a sample against real Alertmanager output is outstanding.
- **The corpus and the baselines share an author.** In particular the `rules`
  baseline encodes the same ambiguity convention the corpus uses to label
  ambiguous cases, so its score there is circular. Read `rules` as an informed
  upper bound. `alertname` and `keyword` are fair baselines.
- **The alert name carries most of the signal.** A dictionary on `alertname`
  scores 0.959 accuracy at zero latency, because alert rules are named after the
  condition they detect. Any model must beat that to justify its cost. This is a
  property of the problem, not a flaw in the evaluation. (This figure read 0.918
  before the ambiguous cases were relabelled from FM-01 to FM-02 on the operator
  policy; 0.918 is the same baseline scored against the superseded labels.)
- **Single-run figures.** Latency is machine- and load-dependent; repeat arms and
  report dispersion before quoting any number.
- **Latency on resumed runs was misreported until 17 December 2026.** `report()`
  divided a run's wall time by every scored prediction, including those read back
  from disk on resume, which understates per-alert latency in proportion to what
  was resumed. The `llama3.1:8b` run printed 10,590 ms/alert for what was
  17,995 ms/alert over the 143 alerts actually inferred. Fixed: the divisor is now
  the number inferred in that invocation, and `summary.csv` carries an `n_timed`
  column recording it. Rows written before this date are affected wherever a run
  was resumed, and `summary.csv` should be regenerated rather than trusted.
- **Cross-model latency is not comparable here.** The Mistral and `llama3.1:8b`
  arms ran on different hosts under different co-resident load. The two
  per-alert figures must not be placed in the same column.
