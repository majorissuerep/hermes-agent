"""Encryption at rest for a Hermes home (design: website/docs/developer-guide/encryption-at-rest.md).

Importing the package is cheap: ``detect`` and ``errors`` need no crypto stack, and the modules
that do (``vault``, ``frames``, ``sqlite``) load only when an encrypted home is actually used.
"""
