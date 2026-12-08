# Approved by the owner on 2026-12-07 (card upstream-home-opens). Human-owned: do not edit without approval.
Feature: A home made by the default Hermes package works on the fork without losing anything

  People arrive from the default Hermes package with config, credentials, sessions, memories and
  skills already in place. Switching to the fork must keep all of it usable on the first launch,
  with no manual migration and nothing deleted.

  Scenario: everything from the default package is still there
    Given a home created by the latest default Hermes release
    And in that home a session "plan the trip", a memory "prefers metric units" and a skill "weekly-report"
    When the user starts the fork on that home
    Then the session "plan the trip" can be resumed with its full history
    And the agent recalls "prefers metric units"
    And the skill "weekly-report" is listed and runs
    And the model and provider the user chose are still selected

  Scenario: a home from an older default release
    Given a home created by the default Hermes release the fork last merged from
    When the user starts the fork on that home
    Then every session, memory, skill and credential from that home is usable

  Scenario: a home from a newer default release than the fork knows
    Given a home whose settings were written by a default Hermes release newer than the fork
    When the user starts the fork on that home
    Then the fork refuses to change that home, naming the newer release and the fork version that can open it
    And the home is byte-for-byte unchanged
