"""Shared by the rule modules so they can raise the same error without importing each other."""


class RuleError(Exception):
    """A change the rules refuse; the message is safe to show the admin."""
