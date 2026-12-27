"""The two ways working with Tekla can fail."""


class TeklaConnectionError(Exception):
    """Tekla is not installed where expected, or has no model open."""


class TeklaAPIError(Exception):
    """Tekla refused or failed an operation."""
