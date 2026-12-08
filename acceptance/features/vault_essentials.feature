# Approved by the owner on 2026-12-07 (card vault-essentials). Human-owned: do not edit without approval.
Feature: Encryption at rest keeps its user-visible guarantees while its machinery shrinks

  The encrypted home is the fork's main difference from the default package and is worth keeping.
  About thirty modules of authority, custody and repair machinery around it are not. These are the
  guarantees a user relies on; anything not needed to keep them can go.

  Scenario: the user unlocks once per session
    Given an encrypted home with passphrase "correct horse"
    When the user starts an interactive session, unlocks with "correct horse" and asks the agent to start a helper agent for "list the repo files"
    Then the helper agent finishes "list the repo files"
    And the user was asked for the passphrase exactly once

  Scenario: the passphrase never lands anywhere readable
    Given an encrypted home with passphrase "correct horse"
    When the user unlocks with "correct horse", runs a session with a helper agent and a scheduled job, then quits
    Then "correct horse" appears in no file in the home, no log, no transcript and no process arguments or environment

  Scenario: a home with lost keys fails closed
    Given an encrypted home whose key material has been deleted
    When the user starts the agent on that home
    Then the agent refuses to start, explaining that the home cannot be unlocked and how to restore it from a backup
    And no new empty settings or history are created in that home
