"""Typed domain failures. Nothing in this project reports a failure as None or a code."""


class DomainError(Exception):
    """Base class for every failure the domain raises deliberately."""


class InvariantViolation(DomainError):
    """A value, or a combination of values, that the domain does not allow to exist."""


class StateConflict(DomainError):
    """The object cannot make the requested transition from the state it is in."""


class InsufficientResource(DomainError):
    """Less of something is available than the operation needs, stock most often."""
