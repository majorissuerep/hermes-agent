# Approved by the owner on 2026-12-07 (card bounded-command-output). Human-owned: do not edit without approval.
Feature: Huge command or file output never floods the conversation, and nothing is lost

  A single noisy build log or file read can use up a whole budget. The agent sees the start and
  end of large output and where to find the rest, which is how lean agents (mini-SWE-agent, Codex,
  OpenHands) keep context small.

  Scenario: a long build log is shortened with a way back to it
    Given a command that prints 200,000 characters ending with "BUILD FAILED at step 7"
    When the agent runs that command
    Then the agent sees the start of the output and "BUILD FAILED at step 7"
    And the agent is told the output was shortened and where the full output is kept
    And the full output can be searched for any line it printed

  Scenario: output just under the limit is untouched
    Given a command that prints 9,000 characters
    When the agent runs that command
    Then the agent sees all 9,000 characters with no shortening note

  Scenario: a huge file is read in parts
    Given a text file of 50,000 lines
    When the agent reads that file without saying which lines
    Then the agent sees the first part of the file and the total number of lines
    And the agent can read any later range of lines on request
