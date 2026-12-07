# Approved by the owner on 2026-12-07 (card terminal-only-scope). Human-owned: do not edit without approval.
Feature: Features outside the fork's terminal scope are refused clearly, and their data is kept

  The fork is a local terminal agent. Messaging gateway, desktop app, web dashboard and editor
  protocol are not part of it. People arriving from the default package must learn this at once,
  and their settings for those features must survive in case they go back.

  Scenario: asking for the messaging gateway
    Given a home from the default Hermes package with a configured Telegram gateway
    When the user asks the fork to start the gateway
    Then the request is refused, saying the gateway is not part of this terminal build and naming the default package as the place to run it
    And the Telegram gateway settings are still in the home with their original values

  Scenario: the terminal agent still works in that home
    Given a home from the default Hermes package with a configured Telegram gateway
    When the user starts an interactive session and asks "what is 2 + 2"
    Then the agent answers in the terminal
    And no network listener is opened
