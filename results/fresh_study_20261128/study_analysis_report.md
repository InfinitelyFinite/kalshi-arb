# Empirical Market Study: Arbitrage Detection, Persistence, and Executability Analysis

> **Generated:** 2026-12-05T12:53:26.250265+00:00 | **Dataset:** `research_snapshots`

## Executive Summary
- **Study Duration:** 1.00 wall-clock hours across 20 verified pairs.
- **Total Valid Pair-Hours:** 19.98 pair-hours.
- **Usable Synchronized Market Data:** 100.0%.
- **Overall Executable Opportunities / Hour:** 0.000 opportunities / hour.

---

## 1. Opportunity Frequency per Pair-Hour (Q1)
Frequency is computed strictly against **valid pair observation hours**, avoiding downtime or missing quote distortions:

| Market Pair ID | Valid Pair-Hours | Raw Opps | Fee-Adjusted Opps | Executable Opps | Executable / Pair-Hour |
|:---|---:|---:|---:|---:|---:|
| `dem-nom-2028-alexandria-ocasio-cortez` | 1.00h | 720 | 0 | 0 | **0.000** |
| `dem-nom-2028-andy-beshear` | 1.00h | 720 | 0 | 0 | **0.000** |
| `dem-nom-2028-cory-booker` | 1.00h | 0 | 0 | 0 | **0.000** |
| `dem-nom-2028-gavin-newsom` | 1.00h | 720 | 0 | 0 | **0.000** |
| `dem-nom-2028-gretchen-whitmer` | 1.00h | 0 | 0 | 0 | **0.000** |
| `dem-nom-2028-jon-ossoff` | 1.00h | 720 | 0 | 0 | **0.000** |
| `dem-nom-2028-josh-shapiro` | 1.00h | 720 | 0 | 0 | **0.000** |
| `dem-nom-2028-kamala-harris` | 1.00h | 720 | 0 | 0 | **0.000** |
| `dem-nom-2028-mark-kelly` | 1.00h | 720 | 0 | 0 | **0.000** |
| `dem-nom-2028-michelle-obama` | 1.00h | 720 | 0 | 0 | **0.000** |
| `dem-nom-2028-pete-buttigieg` | 1.00h | 0 | 0 | 0 | **0.000** |
| `dem-nom-2028-rahm-emanuel` | 1.00h | 720 | 0 | 0 | **0.000** |
| `dem-nom-2028-raphael-warnock` | 1.00h | 720 | 0 | 0 | **0.000** |
| `dem-nom-2028-wes-moore` | 1.00h | 720 | 0 | 0 | **0.000** |
| `rep-nom-2028-donald-trump-jr` | 1.00h | 0 | 0 | 0 | **0.000** |
| `rep-nom-2028-jd-vance` | 1.00h | 720 | 0 | 0 | **0.000** |
| `rep-nom-2028-marco-rubio` | 1.00h | 720 | 0 | 0 | **0.000** |
| `rep-nom-2028-ron-desantis` | 1.00h | 62 | 0 | 0 | **0.000** |
| `rep-nom-2028-ted-cruz` | 1.00h | 720 | 0 | 0 | **0.000** |
| `rep-nom-2028-tucker-carlson` | 1.00h | 720 | 0 | 0 | **0.000** |

---

## 2. Opportunity Funnel & Drop-Off Reasons (Q2)
Stage-by-stage classification progression across the research period:

| Funnel Stage | Count | Transition Conversion % |
|:---|---:|---:|
| 1 Total Pair Evaluations | 28,800 | — |
| 2 Raw Pricing Opportunities | 10,862 | — |
| 3 Fee Adjusted Opportunities | 0 | — |
| 4 Executable Candidate Observations | 0 | — |
| 5 Distinct Executable Episodes | 0 | — |

### Primary Rejection & Drop-Off Reasons
| Reject Reason Code | Filtered Count | Description / Mechanism |
|:---|---:|:---|
| `STALE_QUOTE` | 9,486 | Top-of-book or depth failure at this threshold |
| `NO_RAW_EDGE` | 8,913 | Top-of-book or depth failure at this threshold |
| `BELOW_MIN_EDGE_AFTER_COSTS` | 5,917 | Top-of-book or depth failure at this threshold |
| `EXCESS_SKEW` | 4,462 | Top-of-book or depth failure at this threshold |
| `UNRELIABLE_TIMESTAMP` | 22 | Top-of-book or depth failure at this threshold |

---

## 3. Distribution of Net Edges (Q3)
- **Sample Size:** 0 executable candidate observations
- **Mean Net Edge:** 0.00¢ | **Median:** 0.00¢ | **Std Dev:** 0.00¢
- **Min Net Edge:** 0.00¢ | **Max Net Edge:** 0.00¢

| Percentile | Net Edge (¢) |
|:---|---:|
| P25 | — |
| P50 | — |
| P75 | — |
| P90 | — |
| P95 | — |

---

## 4. Opportunity Persistence & Duration (Q4)
- **Distinct Episodes Tracked:** 0
- **Mean Persistence Duration:** 0.00s
- **Median Duration:** 0.00s

### Survival Across Latency & Persistence Thresholds
| Threshold | Surviving Episodes | Survival Rate % |
|:---|---:|---:|
| Persistence ≥ 0 seconds | 0 | 0.0% |
| Persistence ≥ 5 seconds | 0 | 0.0% |
| Persistence ≥ 10 seconds | 0 | 0.0% |
| Persistence ≥ 30 seconds | 0 | 0.0% |

---

## 5. Order Book Depth & Fillability (Q5)
- **Average Resting YES Depth:** 81985.3 contracts
- **Average Resting NO Depth:** 18921.1 contracts

| Order Size $q$ (Contracts) | Fillability Rate % | Successful Fill Count |
|:---|---:|---:|
| 1 contracts | 100.0% | 14,400 |
| 10 contracts | 100.0% | 14,400 |
| 50 contracts | 100.0% | 14,400 |

---

## 6. Data Synchronization & Quality (Q7)
- **Usable Synchronized Pair Time:** **100.0%**
- **Median Quote Skew:** None ms (P95: None ms)
- **Median Quote Age:** None s (P95: None s)
- **Missing Exchange Timestamp %:** 100.0%

---
*Empirical analysis report compiled by `scripts/analyze_study.py` for Step 13 Senior Seminar.*