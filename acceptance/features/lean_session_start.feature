# Approved by the owner on 2026-12-07 (card lean-session-start). Human-owned: do not edit without approval.
Feature: A new session starts with a small fixed prompt and a few core tools

  Today the fork sends about 16.7k tokens of instructions and 33 tool descriptions before the user
  types anything; Pi does real coding work with about 1.1k. Every token there is paid on every
  turn. A session should start small and load memory, skills and extra tools only when a task
  needs them.

  Scenario: a fresh session is small
    Given a fresh home with the default settings
    When the user starts a session and asks "what is 2 + 2"
    Then the instructions and tool descriptions sent before the question take at most 4,000 tokens
    And the agent answers "4"

  Scenario: a skill is loaded only when needed
    Given a home with 40 installed skills including "weekly-report"
    When the user asks the agent to "write the weekly report"
    Then the agent uses the skill "weekly-report"
    And before that request, only the names and one-line descriptions of the skills had been sent

  Scenario: core tools are enough for a coding task
    Given a repository with a failing test "test_total"
    When the user asks the agent to make "test_total" pass
    Then the test passes
    And the agent was offered no more than the core tools for reading, writing, editing and running commands plus memory and skills
