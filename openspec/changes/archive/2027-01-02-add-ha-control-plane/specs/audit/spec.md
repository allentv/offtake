# Spec Delta

## MODIFIED Requirements

### Requirement: The audit trail is append-only

Events SHALL only ever be appended; once written, an event SHALL NOT be
modified or deleted through any API, query parameter, or CLI command. The
store SHALL assign each event a strictly increasing sequence position with
no gaps.

#### Scenario: Later writes never touch earlier events

- **WHEN** new events are appended after existing ones exist
- **THEN** the previously stored events are byte-for-byte unchanged and
  sequence positions remain contiguous from the first event

#### Scenario: No per-event deletion surface exists

- **WHEN** an operator looks for a way to remove a single recorded event
- **THEN** no API, query parameter, or command offers one

#### Scenario: Concurrent appends keep positions contiguous

- **WHEN** two or more control-plane processes sharing the same store
  append events concurrently
- **THEN** the resulting sequence positions are strictly increasing with
  no gaps and no duplicates

### Requirement: The trail is tamper-evident and verifiable from the CLI

Each stored event SHALL carry a sha256 chain entry computed over the
previous entry and the event's canonical content, and `offtake audit
verify` SHALL check the chain: exit `0` when intact, `1` when a hash
mismatch, edit, or sequence gap is found, and `2` when the audit store
cannot be opened or read.

#### Scenario: An intact trail verifies clean

- **WHEN** `offtake audit verify` runs against an unmodified trail
- **THEN** it exits `0`

#### Scenario: A tampered or truncated trail is detected

- **WHEN** a stored event's content is altered out-of-band or trailing
  events are deleted
- **THEN** `offtake audit verify` exits `1` without modifying the store

#### Scenario: An unreadable store is a configuration error

- **WHEN** the audit store is missing or cannot be read
- **THEN** `offtake audit verify` exits `2`

#### Scenario: A trail appended by several processes verifies clean

- **WHEN** events appended concurrently by different control-plane
  processes are checked with `offtake audit verify`
- **THEN** it exits `0`
