# Spec Delta

## ADDED Requirements

### Requirement: The node input suggests catalog relation names

The Develop screen's node-name input SHALL offer a suggestion dropdown
whose entries come from `GET /api/catalog`'s cataloged relation names —
fetched at most once while the screen is open, filtered client-side only
after typing settles rather than on every keystroke, and capped at 10
visible suggestions. With no persisted catalog or a failed catalog fetch
the input SHALL behave exactly as it does without the feature: no
dropdown, no change to what it accepts, and no new error surface.

#### Scenario: Suggestions come from the catalog

- **GIVEN** a persisted catalog with relation names
- **WHEN** the user types part of a relation name into the node input
- **THEN** a dropdown offers up to 10 catalog relation names matching the
  typed text

#### Scenario: Typing settles before suggestions update

- **WHEN** the user types continuously in the node input
- **THEN** the suggestion list updates once the input settles rather than
  on every keystroke

#### Scenario: No catalog keeps the plain input

- **WHEN** `GET /api/catalog` answers with the standard 404 not-found
  envelope or fails
- **THEN** the node input accepts, prefills, and submits exactly as it
  does today, with no dropdown and no error notice replacing the screen

#### Scenario: No matches shows no dropdown

- **WHEN** the settled input text matches no catalog relation name
- **THEN** no dropdown is shown and typing continues to edit the input
  normally

### Requirement: Suggestions prefill only and never widen what can be submitted

Choosing a suggestion SHALL only place that exact name into the node
input: it SHALL NOT send any request, change the URL, or alter what
submittable text is — actions still submit the input's verbatim text
against the server's exact-name selector rule, which remains the only
validation authority, and the existing helper text saying so remains
visible. The `?node=` deep-link prefill SHALL populate the input before
any suggestion interaction and stay until the user edits it.

#### Scenario: Selecting a suggestion sends nothing

- **WHEN** the user chooses a suggestion with the pointer or keyboard
- **THEN** the input holds that exact name, no request is sent, and a
  later action submits exactly that verbatim text

#### Scenario: Keyboard selection and dismissal

- **WHEN** the suggestion dropdown is open and the user presses
  ArrowDown or ArrowUp, then Enter, or presses Escape
- **THEN** the arrow keys move the highlighted suggestion, Enter fills
  the input with the highlighted exact name and closes the dropdown, and
  Escape closes the dropdown leaving the input unchanged

#### Scenario: Deep-link prefill stays until edited

- **WHEN** the screen loads from a URL with `?node=<name>` and the user
  does not edit the node input
- **THEN** the input keeps `<name>` regardless of suggestion activity
