# Approved by the owner on 2026-12-07 (card specs-are-locked). Human-owned: do not edit without approval.
Feature: An agent cannot weaken an approved spec or the checks behind it

  The human owns the specs. Today an agent cannot edit an approved card without losing its
  approval, but once a card is focused the agent may rewrite the step definitions that check it,
  and shell writes are not watched at all. A spec the agent can quietly loosen proves nothing.

  Scenario: loosening a check that an approved card relies on
    Given an approved and focused card "balance-shown" whose outcome check compares the balance exactly
    When an agent changes that check so it accepts any balance
    Then the change is refused, naming "balance-shown" as the card it would weaken
    And the check still compares the balance exactly

  Scenario: adding a check for a new step is allowed
    Given an approved and focused card with a step that has no check yet
    When an agent adds a check for that step
    Then the check is added
    And the card still needs to fail before the implementation and pass after it

  Scenario: writing through the shell is caught too
    Given an approved and focused card "balance-shown"
    When an agent rewrites its check through a shell command instead of the editor
    Then the change is refused or reported before it can be committed, naming "balance-shown"
