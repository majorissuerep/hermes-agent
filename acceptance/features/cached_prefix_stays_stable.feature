# Approved by the owner on 2026-12-07 (card cached-prefix-stays-stable). Human-owned: do not edit without approval.
Feature: Each turn reuses what the provider already cached

  Prompt caching is what makes long sessions affordable. Between compactions the start of every
  request must be exactly what was sent before, and compaction must free enough room that its
  cache reset pays for itself.

  Scenario: ordinary turns only append
    Given a session on a provider with prompt caching
    When the user sends three messages that each make the agent run a command
    Then each request starts with exactly the content of the request before it
    And the provider reports cached input tokens on every request after the first

  Scenario: settings changed mid-session wait for the next session
    Given a running session
    When the user adds a new memory and installs a new skill
    Then the next request still starts with exactly the content of the request before it
    And the new memory and skill are offered from the next session onward

  Scenario: compaction happens rarely and frees a lot
    Given a working budget of 48,000 tokens
    And a task long enough to reach the budget several times
    When the agent works the task to the end
    Then each compaction brings the request below 24,000 tokens
