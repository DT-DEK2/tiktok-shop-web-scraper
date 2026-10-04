# ADR-003: English only for docs and source strings

## Status

Accepted

## Date

2026-09-24

## Context

The template is copied into many projects and read by contributors, reviewers
and agents. Mixed-language documentation and messages make review harder and
force every new file to guess which language to use.

## Decision

Everything a human reads in this repo is written in English: `README.md`,
`AGENTS.md`, `docs/` including the ADRs, docstrings and code comments, log and
error messages, and comments in `.env.example`, the Dockerfile and workflow
files. No emoji anywhere; use ASCII markers (`->`, `OK`, `[TAG]`). Wrapped-tool
output and proper nouns stay as they are.

## Alternatives Considered

### Keep the local language

- Pros: no translation work.
- Cons: the technical vocabulary (Python, Docker, CI terms) is English anyway;
  reviewers keep switching languages.
- Rejected: consistency wins.

### Hybrid (English docs, local comments)

- Pros: less churn in code comments.
- Cons: the boundary is fuzzy and impossible to check mechanically.
- Rejected: one rule is easier to follow and verify.

## Consequences

- New files start in English; identifiers were already English.
- A review comment can point at this ADR instead of arguing about language.
