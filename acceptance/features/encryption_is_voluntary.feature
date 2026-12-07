# Approved by the owner on 2026-12-07 (card encryption-is-voluntary). Human-owned: do not edit without approval.
Feature: Encryption is the default but voluntary, and turning it down on an encrypted home decrypts it

  The fork does not force encryption. Setup encrypts unless the user deliberately says otherwise
  with the non-default answer, and someone who says otherwise on an already encrypted home gets a
  plain home the default Hermes package can use.

  Scenario: accepting the default encrypts the home
    Given a fresh machine with no Hermes home
    When the user runs setup and presses Enter at "Keep this home unencrypted? [y/N]"
    Then the home is encrypted
    And the default Hermes package cannot read its sessions or settings

  Scenario: answering y keeps a new home plain
    Given a fresh machine with no Hermes home
    When the user runs setup and answers "y" at "Keep this home unencrypted? [y/N]"
    Then the home is not encrypted
    And the default Hermes package opens the home and uses its settings

  Scenario: the y flag keeps a home plain without a prompt
    Given a fresh machine with no Hermes home
    When the user runs setup with the y flag
    Then the user is not asked about encryption
    And the home is not encrypted

  Scenario: answering y on an encrypted home decrypts it for the default package
    Given an encrypted home with passphrase "correct horse" holding a session "private notes" and a memory "deploys go through staging"
    When the user runs setup on that home, answers "y" at "Keep this home unencrypted? [y/N]" and unlocks with "correct horse"
    Then the home is no longer encrypted
    And the default Hermes package resumes "private notes" with its full history
    And the default Hermes package recalls "deploys go through staging"

  Scenario: decryption with the wrong passphrase changes nothing
    Given an encrypted home with passphrase "correct horse"
    When the user runs setup on that home, answers "y" at "Keep this home unencrypted? [y/N]" and unlocks with "wrong horse"
    Then decryption is refused with a reason the user can act on
    And the home is byte-for-byte unchanged and still opens with "correct horse"

  Scenario: an interrupted decryption leaves a working encrypted home
    Given an encrypted home with passphrase "correct horse" holding a session "private notes"
    When the user runs setup on that home with the y flag, unlocks with "correct horse" and decryption is interrupted halfway
    Then the home is still encrypted and opens with "correct horse"
    And the session "private notes" is intact
