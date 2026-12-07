# Approved by the owner on 2026-12-07 (card fork-home-upgrades). Human-owned: do not edit without approval.
Feature: A home made by an earlier fork build opens on the normalized build

  Existing fork users hold encrypted homes with history, memories and credentials, including
  credentials for providers the fork no longer offers. After the reset they unlock with the same
  passphrase and continue where they were.

  Scenario: an encrypted fork home continues after the reset
    Given an encrypted home created by the fork build 395a0c5af with passphrase "correct horse"
    And in that home a session "refactor billing" and a memory "deploys go through staging"
    When the user starts the normalized build on that home and unlocks with "correct horse"
    Then the session "refactor billing" can be resumed with its full history
    And the agent recalls "deploys go through staging"
    And the home is still encrypted

  Scenario: credentials for a retired provider survive
    Given an encrypted fork home holding a credential for a provider the normalized build does not offer
    When the user starts the normalized build on that home and unlocks it
    Then the credential for that provider is still stored
    And the user is told that provider is not available in this build

  Scenario: a wrong passphrase changes nothing
    Given an encrypted home created by the fork build 395a0c5af with passphrase "correct horse"
    When the user starts the normalized build on that home and unlocks with "wrong horse"
    Then unlocking is refused with a reason the user can act on
    And the home is byte-for-byte unchanged
