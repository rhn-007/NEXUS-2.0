# NEXUS Memory Architecture

SQLite remains the persistent source of truth. The Stage 1 application-facing
memory service is `memory.store.MemoryStore`; legacy `MemoryDatabase` APIs
remain available while existing call sites migrate incrementally.

## Memory categories

| Category | Meaning | Examples |
|---|---|---|
| Semantic | Durable personal facts | interests, skills, goals, background |
| Episodic | Time-bound interactions and events | conversations, decisions, project milestones |
| Procedural | How NEXUS should work with the user | response preferences, learning and workflow preferences |
| Associative | Evidence-backed links and derived patterns | explicit connections and recurring themes |

Researched external knowledge remains in the separate `knowledge` store. It is
not returned by personal-memory search.

## Stage 1 foundation

Each memory record has a stable SQLite ID and metadata for category,
provenance, confidence, source type, source identifier, evidence, status,
creation/update timestamps and supersession linkage. Existing databases are
upgraded incrementally with additive columns and indexes. Existing rows and
table identities are preserved.

`MemoryStore` centralises create, get, search, correction, deletion and
evidence-inspection operations. It validates category, provenance and
confidence values and prevents exact active duplicates. Existing manager
interfaces and database methods remain available for compatibility.

## Existing write and recall pipeline

The deterministic detector handles clear personal statements. The existing
local semantic processor is used only behind its extraction gate. Assistant
messages and assistant suggestions are not used as evidence of user facts.
Ordinary conversation does not trigger an additional model call.

The conversation transcript remains owned by `core/conversation.py`.
Associative relationships remain owned by `memory/associative_memory.py`.
Research knowledge remains separate from personal memory.

## Lifecycle and reliability

- SQLite is authoritative; in-memory fact snapshots are caches.
- Fact creation is transactional and exact active duplicates are idempotent.
- Memory evidence and provenance are inspectable.
- Confidence and provenance are validated at the service boundary.
- Existing foreign-key cascades remove relationships when a fact is deleted.
- Database schema changes are additive; no destructive migration is performed.
- Existing legacy APIs remain available during incremental migration.

## Scope

This stage establishes a unified persistence and lifecycle interface. Advanced
semantic retrieval, asynchronous consolidation, richer episodic indexing and
user-facing memory controls remain later stages. This is retrieval-augmented
memory, not model fine-tuning.
