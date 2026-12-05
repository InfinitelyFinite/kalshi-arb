# Empirical Market Study: Arbitrage Detection, Persistence, and Executability Analysis

> **Generated:** 2026-11-09T22:09:42.841997+00:00 | **Dataset:** `research_snapshots`

## Executive Summary
- **Study Duration:** 8.20 wall-clock hours across 20 verified pairs.
- **Total Valid Pair-Hours:** 134.92 pair-hours.
- **Usable Synchronized Market Data:** 69.8%.
- **Overall Executable Opportunities / Hour:** 2909.268 opportunities / hour.

---

## 1. Opportunity Frequency per Pair-Hour (Q1)
Frequency is computed strictly against **valid pair observation hours**, avoiding downtime or missing quote distortions:

| Market Pair ID | Valid Pair-Hours | Raw Opps | Fee-Adjusted Opps | Executable Opps | Executable / Pair-Hour |
|:---|---:|---:|---:|---:|---:|
| `dem-nom-2028-alexandria-ocasio-cortez` | 8.20h | 2260 | 1985 | 1985 | **242.162** |
| `dem-nom-2028-andy-beshear` | 8.20h | 1912 | 1384 | 1384 | **168.842** |
| `dem-nom-2028-cory-booker` | 8.20h | 1944 | 1593 | 1593 | **194.339** |
| `dem-nom-2028-gavin-newsom` | 8.20h | 2188 | 1922 | 1906 | **232.524** |
| `dem-nom-2028-gretchen-whitmer` | 8.20h | 2158 | 1877 | 1877 | **228.986** |
| `dem-nom-2028-jon-ossoff` | 8.20h | 2128 | 1673 | 1673 | **204.099** |
| `dem-nom-2028-josh-shapiro` | 8.20h | 2232 | 1888 | 1888 | **230.328** |
| `dem-nom-2028-kamala-harris` | 8.20h | 2476 | 2367 | 2367 | **288.764** |
| `dem-nom-2028-mark-kelly` | 8.20h | 1926 | 1560 | 1560 | **190.314** |
| `dem-nom-2028-michelle-obama` | 8.20h | 1859 | 1298 | 1298 | **158.351** |
| `dem-nom-2028-pete-buttigieg` | 8.20h | 1818 | 1314 | 1314 | **160.303** |
| `dem-nom-2028-rahm-emanuel` | 8.20h | 2080 | 1760 | 1760 | **214.713** |
| `dem-nom-2028-raphael-warnock` | 8.20h | 2003 | 1598 | 1598 | **194.949** |
| `dem-nom-2028-wes-moore` | 8.20h | 2040 | 1653 | 1653 | **201.659** |
| `rep-nom-2028-donald-trump-jr` | 3.36h | 16 | 0 | 0 | **0.000** |
| `rep-nom-2028-jd-vance` | 3.36h | 16 | 0 | 0 | **0.000** |
| `rep-nom-2028-marco-rubio` | 3.36h | 8 | 0 | 0 | **0.000** |
| `rep-nom-2028-ron-desantis` | 3.36h | 16 | 0 | 0 | **0.000** |
| `rep-nom-2028-ted-cruz` | 3.36h | 16 | 0 | 0 | **0.000** |
| `rep-nom-2028-tucker-carlson` | 3.36h | 16 | 0 | 0 | **0.000** |

---

## 2. Opportunity Funnel & Drop-Off Reasons (Q2)
Stage-by-stage classification progression across the research period:

| Funnel Stage | Count | Transition Conversion % |
|:---|---:|---:|
| 1 Total Pair Evaluations | 73,720 | — |
| 2 Raw Pricing Opportunities | 29,112 | — |
| 3 Fee Adjusted Opportunities | 23,872 | — |
| 4 Executable Candidate Observations | 23,856 | — |
| 5 Distinct Executable Episodes | 23,856 | — |

### Primary Rejection & Drop-Off Reasons
| Reject Reason Code | Filtered Count | Description / Mechanism |
|:---|---:|:---|
| `NO_RAW_EDGE` | 44,232 | Top-of-book or depth failure at this threshold |
| `BELOW_MIN_EDGE_AFTER_COSTS` | 4,992 | Top-of-book or depth failure at this threshold |
| `MISSING_TIMESTAMP` | 640 | Top-of-book or depth failure at this threshold |

---

## 3. Distribution of Net Edges (Q3)
- **Sample Size:** 23856 executable candidate observations
- **Mean Net Edge:** 15.37¢ | **Median:** 11.50¢ | **Std Dev:** 11.93¢
- **Min Net Edge:** 2.10¢ | **Max Net Edge:** 60.90¢

| Percentile | Net Edge (¢) |
|:---|---:|
| P25 | 6.00¢ |
| P50 | 11.50¢ |
| P75 | 22.20¢ |
| P90 | 33.30¢ |
| P95 | 40.60¢ |

---

## 4. Opportunity Persistence & Duration (Q4)
- **Distinct Episodes Tracked:** 23856
- **Mean Persistence Duration:** 0.62s
- **Median Duration:** 0.00s

### Survival Across Latency & Persistence Thresholds
| Threshold | Surviving Episodes | Survival Rate % |
|:---|---:|---:|
| Persistence ≥ 0 seconds | 23856 | 100.0% |
| Persistence ≥ 5 seconds | 6 | 0.0% |
| Persistence ≥ 10 seconds | 6 | 0.0% |
| Persistence ≥ 30 seconds | 6 | 0.0% |

---

## 5. Order Book Depth & Fillability (Q5)
- **Average Resting YES Depth:** 274.0 contracts
- **Average Resting NO Depth:** 109.1 contracts

| Order Size $q$ (Contracts) | Fillability Rate % | Successful Fill Count |
|:---|---:|---:|
| 1 contracts | 100.0% | 36,860 |
| 10 contracts | 100.0% | 36,860 |
| 50 contracts | 100.0% | 36,860 |

---

## 6. Data Synchronization & Quality (Q7)
- **Usable Synchronized Pair Time:** **69.8%**
- **Median Quote Skew:** 0.0 ms (P95: 0.0 ms)
- **Median Quote Age:** 0.0 s (P95: 0.0 s)
- **Missing Exchange Timestamp %:** 0.61%

---
*Empirical analysis report compiled by `scripts/analyze_study.py` for Step 13 Senior Seminar.*