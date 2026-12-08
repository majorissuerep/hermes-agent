# Approved by the owner on 2026-12-07 (card working-context-budget). Human-owned: do not edit without approval.
Feature: Every model call fits a fixed working-context budget, whatever the model's window

  Recent studies (NVIDIA 2026 "You don't need long context", CliffCompaction 2026) show frontier
  models solve coding tasks as well or better with 16-48k tokens of working context, at a fraction
  of the cost. The agent should work inside a token budget per model, not a share of the
  advertised window.

  Scenario: a long task on a model with a huge window stays inside the budget
    Given a model with a 1,000,000 token window and a working budget of 48,000 tokens
    And a task that reads twenty large files and runs forty commands
    When the agent works the task to the end
    Then no request sent to the model is larger than 48,000 tokens
    And the user's original request is in every request word for word

  Scenario: the most recent work is kept verbatim
    Given a model with a working budget of 48,000 tokens
    And a session that has just crossed the budget
    When the agent makes its next request
    Then the last user message and the agent's latest command and its result are in that request word for word
    And older command results are replaced by a short note saying they were dropped and how to get them again

  Scenario: a budget too small to work in is refused
    Given a working budget set to 8,000 tokens
    When the user starts a session
    Then the session refuses to start, naming 16,000 tokens as the smallest budget and how to change it
    And the setting is left as the user wrote it
