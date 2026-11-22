# SAS PRO Short Squeeze Intelligence — implementation plan

## Scope

Create a standalone SAS PRO section that consolidates the existing borrow-pressure
experience and adds verified short-interest, free-float, corporate-action,
technical-context, lifecycle-history, and analyst-note views.

This branch is isolated from `main`. The stable backup branch is not a development
target and must remain unchanged.

## Non-negotiable isolation rules

1. Do not change the existing stock-radar candidate discovery, ranking, gates,
   entry/stop/target calculations, or Telegram publishing.
2. Do not register a new scheduler task or Telegram sender for this feature.
3. Do not change subscription rules or FREE/PRO entitlements in this foundation step.
4. Reuse existing quote, technical, news, borrow, and cache services through
   read-only adapters in later steps; do not fork those engines.
5. The new section remains disabled unless
   `SAS_SHORT_SQUEEZE_INTELLIGENCE_ENABLED=1` is explicitly configured.
6. Missing data must remain missing; numeric zero is a valid observed value.
7. Every displayed market datum must carry source, observation time, and freshness.
8. Borrow availability is not short interest. Do not derive one from the other.
9. Free float, shares outstanding, short interest, and shares available to borrow
   are distinct measures and must remain separate in storage and presentation.
10. Do not expose a squeeze probability or actionable trading signal from the
    data-only foundation.

## Existing components confirmed in the repository

- `app/borrow_radar.py`: ChartExchange / Interactive Brokers borrow-fee adapter,
  including latest values and a history payload.
- `app/main.py`: existing API surface and existing borrow adapter import.
- `app/lowfloat_provider.py`: optional low-float discovery provider.
- `app/news.py`: corporate events and news helpers.
- `app/stock_report_enrichment.py`: stock-report enrichment and SEC-related logic.
- `web/index.html`, `web/assets/app-ticker-fix-20261015.js`, and
  `web/assets/short-squeeze-radar.css`: current web experience and presentation.

The current borrow adapter explicitly documents that its available-share and fee
data are not short-interest totals. Preserve that distinction.

## Proposed architecture

### Read-only adapters

- Borrow: reuse `fetch_borrow_data(symbol)`; retain provider timestamp and URL.
- Short interest: FINRA's Consolidated Short Interest dataset is documented in
  the FINRA Developer Center. Access requires a FINRA API credential and dataset
  entitlement; do not assume anonymous/public access. The adapter remains disabled
  until credentials and commercial-use terms are verified. FINRA reports positions
  on a twice-monthly schedule; this is not daily short-sale volume.
- Float and shares outstanding: an opt-in FMP Stable API adapter now reads
  `/stable/shares-float`, preserving `date`, `freeFloat`, `floatShares`, and
  `outstandingShares`. FMP currently documents current-day float, not historical
  daily float; do not fabricate a historical series.
- SEC events: an opt-in SEC submissions adapter now reads the submissions JSON
  for a known CIK, with a configured contact email in the User-Agent. Ticker-to-CIK resolution now uses SEC's official `company_tickers.json`; filing-content classification remains future work.
- Splits: reuse the existing corporate-event path as a discovery signal, then
  verify material events against an authoritative filing or issuer source.
- Technical context: consume existing quote/technical analysis outputs without
  modifying their calculations or downstream radar decisions.

### Feature-owned data model (later migration)

- `short_squeeze_snapshots`: timestamped per-symbol observations.
- `short_squeeze_sources`: source, URL, observed-at, fetched-at, freshness,
  and validation status.
- `short_squeeze_float`: free float and shares outstanding as separate fields.
- `short_squeeze_events`: split, reverse split, offering, warrant, dilution,
  and filing events.
- `short_squeeze_stages`: stage changes with evidence and timestamps.
- `short_squeeze_notes`: analyst notes with author and created-at.
- `short_squeeze_scores`: versioned score components and completeness metadata.

The implementation currently adds `short_squeeze_snapshots` through the existing SQLAlchemy metadata creation path. It does not alter existing radar tables.

### User interface (later step)

A new navigation entry and dedicated page should contain:
1. Overview and data completeness.
2. Borrow pressure and historical changes.
3. Official short interest and days-to-cover where available.
4. Free float and shares outstanding.
5. Technical context and support/resistance.
6. Corporate actions, dilution, and news.
7. Lifecycle history and analyst notes.

The existing borrow view should be moved/reused inside the new section only after
feature parity is verified. Do not remove the old entry in the same change that
introduces the new route.

## Scoring policy (not implemented in foundation)

The previously discussed 25/25/15/15/10/10 weighting is a candidate research
model only, not an approved live score. Before implementing any score:
- define formulas and source freshness limits;
- define how conflicting sources are handled;
- prevent missing fields from being silently redistributed;
- show coverage and score version;
- backtest against dated historical observations;
- label the result as an analytical score, not squeeze probability.

The existing borrow-pressure score and PRO blend must not be changed by this work.

## Test and release gates

### Foundation gate
- feature flag defaults off;
- feature flag requires explicit opt-in;
- zero and missing are distinguished;
- borrow availability is not mapped to short interest;
- no score or signal is generated;
- new code imports no production radar, scheduler, Telegram, or subscription module.

### Integration gate (future)
- API contract and authentication tests;
- FREE/PRO access tests without changing entitlements;
- provider timeout, rate-limit, stale-data, and malformed-response tests;
- source conflict and timestamp tests;
- reverse-split and dilution-event tests;
- UI mobile/desktop regression tests;
- snapshot comparison proving the stock-radar and Telegram outputs are unchanged.

### Release gate
- feature remains off by default;
- staging smoke tests pass;
- explicit operator enablement;
- rollback is disabling the feature flag or reverting the feature branch;
- merge to `main` only after review and approval.

## Current implementation status

- [x] Create isolated feature branch from `main`.
- [x] Add data-only module with opt-in feature flag.
- [x] Add isolation and data-contract tests.
- [ ] Execute the updated 12-test suite in the project's CI/runtime; the earlier 8-test result predates the new adapters.
- [x] Add a read-only adapter for the existing ChartExchange / Interactive Brokers borrow service.
- [x] Add a PRO-authenticated API route behind the feature flag (`/api/short-squeeze/{symbol}`).
- [x] Add feature-owned snapshot persistence through SQLAlchemy `create_all`; verify existing SQLite migration behavior in staging.
- [x] Add dedicated UI navigation, icon, overview cards, borrow-history chart, and SEC filing list.
- [ ] Run integration and regression tests.
- [ ] Review before any merge or production enablement.

## Current safety statement

The feature branch now adds an isolated module, tests, documentation, a PRO-authenticated read-only API route guarded by the opt-in feature flag, optional FMP float data, SEC ticker-to-CIK submissions lookup, an independent snapshot-history table, and a dedicated UI with borrow-history visualization. FINRA live access remains disabled pending credentials and dataset entitlement. The existing `/api/borrow-fee/{symbol}` route and `app/borrow_radar.py` provider are not modified. No scheduler, radar gates, or Telegram publishing are changed. The feature remains unavailable unless `SAS_SHORT_SQUEEZE_INTELLIGENCE_ENABLED=1` is explicitly configured. The updated tests and full runtime/UI integration checks still require execution before release.
