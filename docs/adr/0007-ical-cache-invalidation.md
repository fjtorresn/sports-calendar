# 0007 — Clear a user's cached iCal feed when their subscriptions change

- **Status:** Accepted
- **Date:** 2026-11-03
- **Supersedes:** the "without explicit invalidation" part of [0004](0004-ical-feed.md)

## Context

ADR 0004 caches each feed for one hour and never invalidates it: event changes come from
the daily sync, so an extra hour of delay didn't matter. Phase 4 lets users change their
subscriptions through the API, and they expect a new subscription to show up on the next
poll, not up to an hour later.

## Decision

- Creating or deleting a subscription deletes that user's cached feed (`ical:{token}`).
  Rotating the token deletes the old key too.
- The deletion happens **after** the database commit, so a poll in between can't rebuild
  and cache the old feed.
- Event changes from syncs are still not invalidated: one sync can touch thousands of
  users' feeds, and the 1-hour TTL is fine there (the reasoning of 0004 still applies).

## Consequences

- ✅ Subscription changes are visible on the calendar app's next refresh.
- ✅ The invalidation is local to the request that caused it: no fan-out.
- ⚠️ The calendar app's own refresh interval (Google: up to ~24 h) is still the bottleneck.
