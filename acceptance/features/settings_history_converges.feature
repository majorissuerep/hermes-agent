# Approved by the owner on 2026-12-07 (card settings-history-converges). Human-owned: do not edit without approval.
Feature: Settings upgrades from the default package and from the old fork each apply exactly once

  The old fork stamped its settings with version 52 for a different change than the default
  package's version 52. A home must never skip an upgrade step or run one twice because of that,
  whichever line of history it came from.

  Scenario: an old fork home gets the upgrade steps it never saw
    Given a fork home whose settings are stamped as version 52 by the old fork
    And in those settings a browser backend choice that the default package's version 52 retires
    When the user starts the normalized build on that home
    Then the retired browser backend choice is gone from the settings
    And every other setting the user chose keeps its value

  Scenario: a default-package home at the same number is not upgraded twice
    Given a home whose settings are stamped as version 52 by the default package
    When the user starts the normalized build on that home
    Then each upgrade step after 52 is applied once
    And every setting the user chose keeps its value

  Scenario: settings of unknown origin are left alone
    Given a home whose settings carry a version that neither the default package nor the fork ever wrote
    When the user starts the normalized build on that home
    Then the build refuses to upgrade the settings, naming the version it found
    And the settings are byte-for-byte unchanged
