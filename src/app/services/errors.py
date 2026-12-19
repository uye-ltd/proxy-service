class ServiceError(Exception):
    """Base class for expected use-case failures rendered by HTTP handlers."""


class NotFoundError(ServiceError):
    """The requested resource does not exist."""


class ConflictError(ServiceError):
    """The request conflicts with the current state of a resource."""


class UnavailableError(ServiceError):
    """A backing service cannot be reached at the moment."""


class InvalidInputError(ServiceError):
    """A value breaks a domain rule; the message never contains the value itself."""
