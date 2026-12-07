# Approved by the owner on 2026-12-07 (card budget-pays-off). Human-owned: do not edit without approval.
Feature: A model gets a tight budget by default only after proving it solves as much for less

  The research is mostly coding benchmarks, its cost numbers are partly estimated, and identical
  runs flip about 9 percent of outcomes. Before a budget becomes a model's default it must be
  measured on real tasks with billed, cache-aware cost.

  Scenario: a model that keeps its success rate gets the budget
    Given a reference set of tasks, each with a check that decides success
    And a model that solves the same share of tasks with a 48,000 token budget as with its full window
    When the model is qualified for the budget
    Then the report shows the success rate and the billed cost for both runs
    And the 48,000 token budget becomes that model's default

  Scenario: a model that loses tasks keeps its old default
    Given a reference set of tasks, each with a check that decides success
    And a model that solves noticeably fewer tasks with a 48,000 token budget
    When the model is qualified for the budget
    Then the model keeps its previous default
    And the report names the tasks it lost
