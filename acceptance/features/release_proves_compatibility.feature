# Approved by the owner on 2026-12-07 (card release-proves-compatibility). Human-owned: do not edit without approval.
Feature: Every release is tried against real homes from every supported origin before it ships

  Compatibility is a promise to people with existing data. Each candidate must be installed into
  fresh machines holding homes from the default package and from earlier fork builds, driven
  through the real terminal, and must keep their data before it is released.

  Scenario: a candidate that keeps every home is released
    Given a release candidate
    And a home from each supported origin, each with a known session, memory, skill and credential
    When the candidate is qualified on Linux and macOS
    Then the report lists, for every origin and platform, that its session, memory, skill and credential were found
    And the candidate is marked releasable

  Scenario: a candidate that loses one memory is held back
    Given a release candidate that drops memories written before a given fork build
    And a home from that fork build with a memory "deploys go through staging"
    When the candidate is qualified
    Then the candidate is marked not releasable
    And the report names the origin, the platform and the missing memory "deploys go through staging"

  Scenario: a platform that was not tried is not reported as passing
    Given a release candidate qualified on Linux only
    When the qualification report is produced
    Then macOS is reported as not verified, not as passing
