# __TITLE__ — Specification

> Archetype: `__ARCHETYPE__` — __SPEC_NOTE__

## 1. Overview

Describe the target system, language/runtime constraints (e.g., Python 3 stdlib only, Node 22, Rust), and clear module boundaries.

## 2. Public Interfaces & Exit Codes

- `0`: Success.
- `2`: Usage, schema, or validation error.
- `3`: Integrity, security, concurrency, or external I/O failure.

## 3. Core Functional Requirements

1. Requirement A (be unambiguous on exact inputs, outputs, sorting, tie-breaking, and canonical serialization).
2. Requirement B.

## 4. Security, Durability & Concurrency Invariants

- Define exact invariants that subtle bugs tend to violate (locking, atomic writes, rollback on failure, symlink/path traversal safety, backwards compatibility).
- Note: Keep this spec completely arm-neutral — never mention any `pstack` skill names or internal workflow steps.
