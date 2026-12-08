# Approved by the owner on 2026-12-07 (card return-to-default-package); scenario 1 reworded 2026-12-08 under the owner's delegation (a `hermes gateway stop` step). Human-owned: do not edit without approval.
Feature: A user can go back to the default Hermes package

  Trying the fork must not lock people in. A user who leaves keeps their sessions, memories,
  skills and settings in a form the default package reads.

  Scenario: an unencrypted home goes back as it is
    Given a home that started on the default Hermes package and has never been encrypted
    And the user has worked on the fork and added a session "fork session"
    When the user stops the fork's local runtime and starts the default Hermes package on that home
    Then the session "fork session" can be resumed with its full history
    And settings the fork does not use are still there with their original values

  Scenario: an encrypted home goes back after the user turns encryption down
    Given an encrypted fork home with a session "private notes" that the user decrypted by answering "y" at setup
    When the user starts the default Hermes package on that home
    Then the session "private notes" can be resumed with its full history

  Scenario: the default package is never pointed at an encrypted home by accident
    Given an encrypted fork home
    When the user starts the default Hermes package on that home
    Then nothing in the encrypted home is overwritten or deleted
