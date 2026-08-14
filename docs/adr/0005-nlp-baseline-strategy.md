# ADR-0005: NLP baseline strategy and the star-rating label assumption

* **Status:** Accepted
* **Date:** 2026-08-11

## Context

The reviews table carries free text in Brazilian Portuguese, present on roughly
42% of reviews in the full export. The dataset contains **no sentiment labels** —
only a 1–5 star rating and an optional comment.

Two things follow, and they are usually conflated:

1. Any "sentiment model" here is really a model of *the rating*, trained on
   text. The label is derived, not observed.
2. The mapping from stars to sentiment classes is a modelling assumption that
   materially changes every reported number.

## Decision

### 1. A linear baseline first, and it must be beaten to be replaced

**TF-IDF (word 1–2 grams + character 3–5 grams) → Logistic Regression.**

Not a placeholder. On short product reviews a linear model over character and
word n-grams is genuinely strong, trains in under a second, and — critically —
is inspectable: `SentimentBaseline.top_features()` shows which tokens drive each
class, which is itself a finding about the corpus.

Specific choices:

* **Character n-grams alongside word n-grams.** Brazilian review text is full of
  misspellings, missing accents, elongations ("naaao", "chegoou") and
  agglutinations. Character features degrade gracefully where word features miss
  entirely.
* **`class_weight="balanced"`.** The corpus is dominated by 5-star reviews and
  the operationally useful class is the negative one.
* **Preprocessing inside the sklearn pipeline.** Train/inference preprocessing
  divergence is the most common silent NLP bug; putting it in the pipeline makes
  it structurally impossible.
* **Accents stripped, negations kept and scope-marked.** `nao recomendo` and
  `recomendo` are opposites; a bag of words that drops `nao` cannot tell them
  apart. Tokens within three positions after a negation cue are prefixed `NEG_`,
  with scope ending at an adversative conjunction (`mas`, `porem`). The stopword
  list is hand-curated because the general-purpose Portuguese lists remove
  negations and intensifiers, which is exactly wrong for sentiment.

### 2. Transformers are deferred, with a stated bar

A Portuguese transformer (BERTimbau) or a multilingual model would very likely
beat this. It is deferred because:

* it adds ~2 GB of dependencies and GPU-shaped infrastructure;
* it makes CI slow enough that it stops being run;
* without the baseline number, the improvement is unmeasurable.

They are an optional extra (`pip install '.[transformers]'`), not a dependency.
**The bar:** a transformer replaces the baseline when it improves macro F1 on
the held-out split by more than 5 points, and the comparison is published with
both confusion matrices.

### 3. The label mapping is an assumption, and it is tested

The default is the conventional cut:

```
1-2 stars → negative      3 stars → neutral      4-5 stars → positive
```

Two alternatives are implemented and runnable, because the choice is not obvious:

| Scheme | Mapping | Why it exists |
| --- | --- | --- |
| `three_class` *(default)* | 1-2 / 3 / 4-5 | Conventional. Materialised in `fact_reviews.sentiment_label` so the SQL and NLP layers cannot drift. |
| `binary_drop_neutral` | 1-2 / — / 4-5 | Reports the highest headline scores *because the hardest class was deleted*. Quoting its accuracy beside a three-class model's is a category error. |
| `binary_negative_vs_rest` | 1-2 / 3-4-5 | Matches the actual operational question: which customers are unhappy enough to act on. |

The 3-star class is genuinely hard and genuinely ambiguous — Brazilian reviewers
use it both for "fine" and for "disappointed but polite". Treating that as a
solved labelling problem would be the assumption most likely to mislead.

CI evaluates all three schemes on every run.

### 4. Accuracy is never reported alone

Enforced by the evaluation module, which always computes accuracy, balanced
accuracy, macro F1, weighted F1, per-class precision/recall/support and the
confusion matrix — plus a **majority-class baseline** returned alongside every
result. On an imbalanced corpus, "80% accurate" means nothing without the
number the trivial model scores.
`test_accuracy_and_macro_f1_diverge_on_imbalanced_data` encodes exactly this
failure.

### 5. Outputs are labelled as predictions

Model outputs are named `predicted_*` and described as predicted signals. A
predicted sentiment is not a customer-stated reason, and neither is evidence of
causality.

## Outcome, measured 2026-08-11 on 40,977 real commented reviews

| Scheme | Test n | Accuracy | Macro F1 | Majority macro F1 |
| --- | ---: | ---: | ---: | ---: |
| `three_class` | 10,238 | 0.801 | 0.655 | 0.262 |
| `binary_negative_vs_rest` | 10,238 | 0.901 | 0.879 | 0.423 |
| `binary_drop_neutral` | 9,349 | 0.938 | 0.926 | 0.415 |

Both predictions in this ADR held:

* **The 3-star class is where the difficulty is.** Per-class F1 under
  `three_class`: negative 0.801, positive 0.894, **neutral 0.269** (recall
  0.334). Deleting it moves macro F1 from 0.655 to 0.926 with no change to the
  model — which is exactly why `binary_drop_neutral` must never be quoted
  alongside the others as though it were an improvement.
* **Negation marking earns its cost.** `nao neg_recomendo` is the 4th-strongest
  negative feature, and 10 negation-marked features appear in the top 100.

One thing this ADR did not anticipate: at the default `min_df=1`, the
top-weighted features are polluted by rare bigrams the regulariser has
overfitted. Accuracy is unaffected, but *interpretation* requires a frequency
filter (`min_df=25`) to be meaningful. The inspectability claim above holds only
with that caveat attached.

## Consequences

* Reported figures now come from the real corpus. Note the denominator: 40,977
  of 99,224 reviews carry text, so NLP results describe 41% of reviews.
* The 1–2 star negative cut is shared with the `negative_review_rate` SQL
  metric. Changing one without the other desynchronises them; a test asserts
  `fact_reviews.sentiment_label` equals the `three_class` mapping exactly.
