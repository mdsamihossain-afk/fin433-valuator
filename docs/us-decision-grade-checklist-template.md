# US Decision-Grade Checklist Template

Use this checklist before issuing a decision-grade BUY/HOLD/SELL for a US run.

## 1) Source hierarchy respected
- [ ] Exchange/issuer/SEC source used where available
- [ ] Secondary vendor fields cross-checked against primary filings
- [ ] Any manual estimate explicitly labeled

## 2) Timestamp lock
- [ ] Single market `as_of_date` used across all methods
- [ ] Price, shares, and peer snapshot tied to same date (or documented nearest prior trading day)

## 3) Required fields complete
- [ ] `market`: price, shares_outstanding, as_of_date
- [ ] `assumptions`: beta, rf, rm, rd, tax rates, terminal g, weights
- [ ] `relative`: q1/q2/q3/fy EPS
- [ ] `forecast`: DDM and FCFF arrays complete and internally consistent

## 4) Reconciliation checks
- [ ] SEC filing figures map to fixture statement rows
- [ ] Assets = Equity + Liabilities (materiality tolerance defined)
- [ ] EPS and net income coherence checks passed

## 5) Contradiction checks
- [ ] Subject excluded from peer mean
- [ ] WACC not replaced by valuation multiple
- [ ] Price lies within supplied 52-week range (or exception explained)

## 6) Confidence and blocker assessment
- [ ] Confidence label assigned (high/medium/low) with rationale
- [ ] Unresolved blockers listed
- [ ] If blocker exists, recommendation marked “not decision-grade”

## 7) Publication gate
- [ ] `standards.decision_grade == true`
- [ ] Snapshot includes source notes, checks, unresolved blockers, confidence
- [ ] Re-run reproducibility confirmed
