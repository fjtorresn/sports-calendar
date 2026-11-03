"""Domain errors raised by services, mapped to HTTP status codes in one place (``app.api.errors``).

They subclass ValueError so the CLI can keep catching ``ValueError``. The API maps only
these classes: a stray ValueError from a bug still surfaces as a 500, not as a 4xx.
"""


class DomainError(ValueError):
    pass


class InvalidInputError(DomainError):
    """The request is well-formed but its values don't make sense (422)."""


class NotFoundError(DomainError):
    pass


class AmbiguousError(DomainError):
    """A name matches several rows (409)."""


class ConflictError(DomainError):
    """The change would clash with existing data, e.g. a duplicate email (409)."""


class AuthenticationError(DomainError):
    """Bad credentials or token. The message is always generic: it must not say which part failed."""


class RateLimitedError(DomainError):
    pass
